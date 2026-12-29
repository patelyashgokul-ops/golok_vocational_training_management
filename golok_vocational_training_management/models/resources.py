from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import SQL


MODULE = "golok_vocational_training_management"
MANAGERS = f"{MODULE}.group_admin,{MODULE}.group_manager"


class Resource(models.AbstractModel):
    _name = "golok.vti.resource"
    _inherit = "golok.vti.unit"
    _description = "Training Resource"

    def _lock_resources(self):
        """Claim resource rows before checking availability or consuming places."""
        if not self:
            return
        self.check_access("read")
        # Allow the FK check of another block to complete, so its own lock
        # attempt can fail fast instead of waiting at INSERT.
        self.lock_for_update(allow_referencing=True)
        # A row lock alone cannot refresh a repeatable-read snapshot. Create a
        # new row version so a stale competing transaction must retry.
        self.env.cr.execute(SQL(
            "UPDATE %s SET write_date = write_date WHERE id IN %s",
            SQL.identifier(self._table), tuple(self.ids),
        ))

    def _check_active(self):
        for record in self:
            if not record.active or not record.institute_id.active:
                raise ValidationError(_("Select an active resource in an active institute."))

    def _related_action(self, target, field):
        self.ensure_one()
        self.check_access("read")
        self.env[f"golok.vti.{target}"].check_access("read")
        action = self.env["ir.actions.actions"]._for_xml_id(f"{MODULE}.action_{target}")
        action["domain"] = [(field, "in", self.ids)]
        action["context"] = {"default_company_id": self.company_id.id}
        if field.endswith("_id"):
            action["context"]["default_" + field] = self.id
        return action


class Schedulable(models.AbstractModel):
    _name = "golok.vti.schedulable"
    _inherit = "golok.vti.resource"
    _description = "Resource with Availability Blocks"

    block_count = fields.Integer(compute="_compute_block_count")

    @api.depends("block_ids.active")
    def _compute_block_count(self):
        for record in self:
            record.block_count = len(record.block_ids.filtered("active"))

    def action_blocks(self):
        return self._related_action("block", self._block_field)

    def _check_bookings(self, start, end, session_id=None):
        self.ensure_one()
        self.env["golok.vti.session"]._check_conflict(
            self._block_field, self.ids, start, end, session_id,
        )

    def _check_slot(self, start, end, exclude=None, session_id=None):
        self.ensure_one()
        self._check_active()
        if start >= end:
            raise ValidationError(_("The end must be later than the start."))
        # Check the entire resource calendar without exposing block details.
        if self.env["golok.vti.block"].sudo().search_count([
            (self._block_field, "=", self.id), ("active", "=", True),
            ("id", "!=", exclude or 0), ("start_at", "<", end), ("end_at", ">", start),
        ], limit=1):
            raise ValidationError(_("This resource is unavailable during the selected time."))
        self._check_bookings(start, end, session_id)


class Instructor(models.Model):
    _name = "golok.vti.instructor"
    _inherit = "golok.vti.schedulable"
    _description = "Training Instructor"
    _block_field = "instructor_id"

    user_id = fields.Many2one(
        "res.users", required=True, ondelete="restrict", check_company=True,
        domain=[("share", "=", False), ("active", "=", True)],
    )
    qualification = fields.Char(required=True)
    specialization = fields.Char()
    trade_ids = fields.Many2many("golok.vti.trade", required=True, check_company=True)
    block_ids = fields.One2many("golok.vti.block", "instructor_id")
    batch_ids = fields.Many2many(
        "golok.vti.batch", "golok_vti_batch_instructor_rel", "instructor_id", "batch_id",
        readonly=True,
    )
    batch_count = fields.Integer(compute="_compute_batch_count")
    _unique_user = models.Constraint(
        "UNIQUE(company_id, user_id)", "This user already has an instructor profile in this company."
    )

    @api.depends("batch_ids.active")
    def _compute_batch_count(self):
        for instructor in self:
            instructor.batch_count = len(instructor.batch_ids.filtered("active"))

    def action_batches(self):
        return self._related_action("batch", "instructor_ids")

    @api.model_create_multi
    def create(self, vals_list):
        if any("batch_ids" in vals for vals in vals_list) or self.env.context.get("default_batch_ids"):
            raise AccessError(_("Assign instructors from the batch."))
        return super().create(vals_list)

    def _check_active(self):
        super()._check_active()
        for instructor in self:
            user = instructor.user_id.sudo()
            if (not user.active or user.share or instructor.company_id not in user.company_ids
                    or not user.has_group(f"{MODULE}.group_instructor")):
                raise ValidationError(_("Select an active internal instructor user for this company."))

    @api.constrains("user_id", "active", "trade_ids", "institute_id", "qualification")
    def _check_profile(self):
        for record in self:
            if not record.active:
                continue
            record._check_active()
            if not (record.qualification or "").strip() or not record.trade_ids:
                raise ValidationError(_("Specify an instructor qualification and at least one trade."))
            if any(not trade.active for trade in record.with_context(active_test=False).trade_ids):
                raise ValidationError(_("Select active trades for this instructor."))

    def write(self, vals):
        if "batch_ids" in vals:
            raise AccessError(_("Assign instructors from the batch."))
        result = super().write(vals)
        if {"trade_ids", "active", "user_id"} & vals.keys():
            self.with_context(active_test=True).batch_ids._check_assignment()
        return result


class Laboratory(models.Model):
    _name = "golok.vti.lab"
    _inherit = "golok.vti.schedulable"
    _description = "Laboratory or Workshop"
    _block_field = "lab_id"

    kind = fields.Selection(
        [("lab", "Laboratory"), ("workshop", "Workshop")], required=True, default="lab",
    )
    capacity = fields.Integer(required=True)
    equipment_summary = fields.Text()
    block_ids = fields.One2many("golok.vti.block", "lab_id")

    @api.constrains("capacity")
    def _check_capacity(self):
        for lab in self:
            if lab.capacity <= 0:
                raise ValidationError(_("Facility capacity must be positive."))

    def _check_roster_size(self, count):
        self.ensure_one()
        self._check_active()
        if not 0 <= count <= self.capacity:
            raise ValidationError(_("The participant count is outside the facility capacity."))


class AvailabilityBlock(models.Model):
    _name = "golok.vti.block"
    _inherit = "golok.vti.configuration"
    _description = "Resource Unavailability"
    _order = "start_at desc, id desc"

    name = fields.Char(string="Reason", required=True)
    instructor_id = fields.Many2one(
        "golok.vti.instructor", check_company=True, ondelete="restrict", index=True,
    )
    lab_id = fields.Many2one("golok.vti.lab", check_company=True, ondelete="restrict", index=True)
    start_at = fields.Datetime(required=True, index=True)
    end_at = fields.Datetime(required=True)

    @api.constrains("instructor_id", "lab_id", "start_at", "end_at", "active")
    def _check_window(self):
        for block in self:
            if bool(block.instructor_id) == bool(block.lab_id):
                raise ValidationError(_("Choose exactly one instructor or facility."))
            if block.start_at >= block.end_at:
                raise ValidationError(_("A block must end after it starts."))
            if block.active:
                resource = block.instructor_id or block.lab_id
                resource._lock_resources()
                resource._check_slot(block.start_at, block.end_at, block.id)

    def write(self, vals):
        if {"instructor_id", "lab_id"} & vals.keys():
            self.check_access("write")
            for field in ("instructor_id", "lab_id"):
                if field in vals and any(record[field].id != vals[field] for record in self):
                    raise ValidationError(_("Archive the block before creating one for a different resource."))
        return super().write(vals)


class Batch(models.Model):
    _name = "golok.vti.batch"
    _inherit = "golok.vti.resource"
    _description = "Training Batch"
    _order = "date_start desc, id desc"

    course_id = fields.Many2one("golok.vti.course", required=True, check_company=True, ondelete="restrict")
    year_id = fields.Many2one("golok.vti.year", required=True, check_company=True, ondelete="restrict")
    trade_id = fields.Many2one(related="course_id.trade_id")
    date_start = fields.Date(required=True)
    date_end = fields.Date(required=True)
    capacity = fields.Integer(required=True)
    instructor_ids = fields.Many2many(
        "golok.vti.instructor", "golok_vti_batch_instructor_rel", "batch_id", "instructor_id",
        check_company=True,
    )
    instructor_count = fields.Integer(compute="_compute_instructor_count")
    can_manage = fields.Boolean(compute="_compute_can_manage")

    @api.depends_context("uid")
    def _compute_can_manage(self):
        self.can_manage = self.env.su or self.env.user.has_groups(MANAGERS)

    @api.depends("instructor_ids.active")
    @api.depends_context("uid", "company")
    def _compute_instructor_count(self):
        instructors = self.env["golok.vti.instructor"].with_context(active_test=True)
        visible = instructors.search([("batch_ids", "in", self.ids)]) if instructors.has_access("read") else instructors
        for batch in self:
            batch.instructor_count = len(batch.instructor_ids & visible)

    def action_instructors(self):
        return self._related_action("instructor", "batch_ids")

    def _remaining_places(self, occupied):
        self.ensure_one()
        if not 0 <= occupied <= self.capacity:
            raise ValidationError(_("Occupied places must be within batch capacity."))
        return self.capacity - occupied

    def _check_places(self, occupied, requested=1):
        self.ensure_one()
        self._lock_resources()
        self._check_active()
        self._check_assignment()
        if requested <= 0 or requested > self._remaining_places(occupied):
            raise ValidationError(_("The batch cannot accommodate this request."))

    @api.constrains("capacity", "date_start", "date_end", "year_id")
    def _check_dates_capacity(self):
        for batch in self:
            if batch.capacity <= 0:
                raise ValidationError(_("Batch capacity must be positive."))
            if not batch.year_id.date_start <= batch.date_start <= batch.date_end <= batch.year_id.date_end:
                raise ValidationError(_("Batch dates must be ordered and within the academic year."))

    @api.constrains("instructor_ids", "course_id", "active", "year_id", "institute_id")
    def _check_assignment(self):
        for batch in self.filtered("active"):
            batch._check_active()
            batch.course_id._check_available()
            if not batch.year_id.active:
                raise ValidationError(_("Select an active academic year."))
            instructors = batch.with_context(active_test=False).instructor_ids
            instructors._check_active()
            for instructor in instructors:
                if batch.trade_id not in instructor.trade_ids:
                    raise ValidationError(_("Each instructor must be qualified for the course trade."))

    def write(self, vals):
        self.check_access("write")
        if not self.env.su and not self.env.user.has_groups(MANAGERS):
            if set(vals) - {"instructor_ids"}:
                raise AccessError(_("Coordinators may only assign instructors."))
            if any(not batch.active for batch in self):
                raise ValidationError(_("Restore this batch before assigning instructors."))
        return super().write(vals)


class AcademicYear(models.Model):
    _inherit = "golok.vti.year"

    @api.constrains("date_start", "date_end")
    def _check_batch_dates(self):
        for year in self:
            self.env["golok.vti.batch"].with_context(active_test=False).search([
                ("year_id", "=", year.id),
            ])._check_dates_capacity()


class Course(models.Model):
    _inherit = "golok.vti.course"

    @api.constrains("trade_id")
    def _check_batch_trade(self):
        for course in self:
            self.env["golok.vti.batch"].search([("course_id", "=", course.id)])._check_assignment()
