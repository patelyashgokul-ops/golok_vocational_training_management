# SkillCraft demonstration · 2026–27

Use an isolated Odoo 20 Community database created with demo data enabled. Installing this add-on creates a separate synthetic SkillCraft Vocational Training Institute company with a generic chart, INR bank journal, posted invoices and registered payments. Avoid using a live company for the demonstration.

The demo loader sets no passwords and sends no invitations. A system administrator can set temporary credentials for the required synthetic users in the isolated database. Each login uses the form `skillcraft.<alias>@example.invalid`. Use separate browser profiles to keep role sessions apart. Select the SkillCraft company and Asia/Kolkata time. Keep a snapshot of the starting database for repeat demonstrations.

| Role | Alias | Person |
|---|---|---|
| Manager | manager | Meera Shah |
| Administrator | admin | Ravi Joshi |
| Admission Officer | admission | Kavita Rao |
| Training Coordinator | coordinator | Neha Desai |
| Electrician instructor | el | Amit Shah |
| Evening instructor | evening | Diya Joshi |
| Lab Manager | lab | Kiran Nair |
| Accountant | accountant | Dev Shah |
| Examination Officer | exam | Priya Mehta |
| Certificate Officer | certificate | Asha Iyer |
| Management Viewer | viewer | Sonal Kapadia |

Other instructor aliases are ft, we, co and au. The catalog includes Fitter, Welder, Computer and Automobile alongside Electrician.

## Rahul Patel

1. As coordinator open Reporting → Training Hours. Rahul is on Basic Electrical Training in EL-001. Five completed theory sessions total 20 hours. Nine completed practical sessions total 2,160 minutes of 2,400 required. His three assessment requirements are prepared and awaiting results. As accountant check INR 15,000 paid with zero due.
2. In Training, select Rahul alone and use Schedule Additional Training. Select Amit Shah and Electrician Lab on 27 July 2026 from 09:30 to 13:30 IST. Reopen his progress. Scheduling leaves 36 hours complete and 4 remaining.
3. Before completing Rahul's booking, try the same time and lab with Mira Shah and Diya Joshi. The lab conflict must prevent the second reservation. Close the rejected wizard.
4. As Amit set actual start, start the session, record actual end, open Attendance, select Present and save 240 minutes. Before completion Rahul still has 36 hours. Complete the session. His practical total is now 40 hours.
5. As coordinator confirm Complete Training. The certificate officer still sees a pending assessment condition. Under Examinations use Assign New Attempt on Rahul's theory, practical and internal assessments. As Amit enter 72/100, 85/100 and 42/50 and use Submit Marks. As examination officer review and approve each submission. The marksheet shows 199/250 and 79.6%.
6. As certificate officer open Certificates → Certificate Eligibility. Issue once, open the register and print the certificate. The QR encodes an internal reference. The register must contain only one issued certificate. The automated check separately attempts repeat issuance and verifies rejection.

## Separate transfer

Mira Shah starts in EL-001 with 36 practical hours, 72/100 approved in theory, INR 10,000 paid and INR 5,000 due. As administrator select Transfer Batch, choose Electrician · Evening (EL-002) and give a reason. Confirm the original attendance remains attached to EL-001, the approved attempt is unchanged and the original invoice retains its paid and outstanding amounts.

The acceptance runner rolls back the journey after rendering its evidence. Browser actions performed manually are saved normally. Restore the original isolated snapshot for a new demonstration.
