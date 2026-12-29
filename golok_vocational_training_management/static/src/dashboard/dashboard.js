import { Component, onMounted, signal, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";

class TrainingDashboard extends Component {
    static template = "golok_vocational_training_management.Dashboard";
    props = useProps({ ...standardActionServiceProps });
    data = signal(null);
    status = signal("loading");
    filters = {};
    request = 0;

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        onMounted(() => this.load());
    }

    change(event) {
        const { name, value } = event.target;
        if (name === "company_id") {
            this.filters = {};
        }
        this.filters[name] = Number(value);
        this.load();
    }

    async load(key = null) {
        const token = ++this.request;
        if (!key) {
            this.data.set(null);
            this.status.set("loading");
        }
        try {
            const result = await this.orm.call("golok.vti.dashboard", "overview", [], {
                ...this.filters, key,
            });
            if (token !== this.request) {
                return;
            }
            if (key) {
                await this.action.doAction(result);
            } else {
                this.data.set(result);
                this.status.set(result.cards.length ? "ready" : "denied");
            }
        } catch (error) {
            if (token === this.request) {
                this.data.set(null);
                this.status.set(error.data?.name === "odoo.exceptions.AccessError" ? "denied" : "error");
            }
        }
    }

    reset() {
        this.filters = {};
        this.load();
    }
}

registry.category("actions").add("golok.vti.dashboard", TrainingDashboard);
