# SOP: Loan Application Processing

| | |
|---|---|
| Applies to | Loan Officers, Credit Managers, Loan Operations, Administrators |
| System | Digital Loan Portal |
| Policy settings | Dual approval above USD 50,000 (`DUAL_APPROVAL_THRESHOLD`) |
| Owner / approver / effective date | To be completed by the bank |

## 1. Purpose

This procedure sets out how a loan application moves from submission to disbursement, who may perform each step, and what evidence is kept. The portal enforces every rule marked **[System]**.

## 2. Roles

| Role | Responsibility | May not |
|---|---|---|
| Loan Officer | Submit applications, request amendments or deletion, cancel on the customer's behalf | Approve, reject or disburse |
| Credit Manager | Approve or reject | Submit, amend or disburse |
| Loan Operations | Disburse approved loans | Submit, amend or approve |
| Administrator | Manage users, review amendment and deletion requests, act as backup approver or disburser | Decide an application they submitted or amended |
| Analyst | View applications (phone masked) and analytics | Change any record |
| Superadmin | Own the platform and custom roles | Bypass separation of duties |

Staff each of Loan Officer, Credit Manager and Loan Operations with different people. Use Administrator as a backup only.

## 3. Lifecycle **[System]**

| From | To | Who |
|---|---|---|
| (new) | Pending | Loan Officer |
| Pending | Approved or Rejected | Credit Manager |
| Pending or Approved | Cancelled | Loan Officer |
| Approved | Disbursed | Loan Operations |

Rejected, Cancelled and Disbursed are final. A customer who wants to proceed later submits a new application.

## 4. Procedure

### 4.1 Submit (Loan Officer)
1. Verify the customer's identity against original documents before entering data.
2. Open **New Application**, complete every field and submit.
3. If the portal reports that the phone number belongs to another customer record, stop and verify identity. Use the registered details, or request an amendment. Do not work around it with a different number. **[System]**

### 4.2 Decide (Credit Manager)
1. Open **Manage Loans**, filter by **Pending**, and select **Review**.
2. Check the details, indicative instalment and history against the credit file.
3. Select **Approve** and record the credit rationale, or select **Reject** with a reason and comment. Both are mandatory. **[System]**
4. Above the dual-approval limit, the first approval is recorded and a second, different person completes it. **[System]**

### 4.3 Disburse (Loan Operations)
1. Filter by **Approved** and select **Review**.
2. Confirm that conditions are met and the beneficiary account is verified.
3. Make the payment, select **Disburse**, and enter the payment reference.

### 4.4 Amend or delete (Loan Officer, then Administrator)
1. Select **Request amendment** or **Request deletion** and give a business reason.
2. A different Administrator reviews it under **Administration > Privileged approvals**. Rejections need a comment. **[System]**
3. Decisions are paused while a request is open. An approved amendment voids any earlier first approval. **[System]**
4. Only pending applications can be amended. Only pending or cancelled applications with no credit decision can be deleted. **[System]**

### 4.5 User access (Administrator)
1. Create accounts with a work email and the minimum role needed.
2. Changes to roles, status, usernames, emails and passwords need a second administrator. **[System]**
3. A Superadmin may unlock a locked account before the 60 minutes end. Verify the caller's identity first (call back on their registered number) and record the reason. Reset the password instead if they forgot it or did not cause the failed sign-ins. **[System]** records who unlocked it and why.
4. Deactivate leavers on their last working day. Review all access every quarter.

## 5. Control matrix

| # | Control | Enforcement |
|---|---|---|
| C1 | Maker cannot decide their own application, including after a username change | [System] |
| C2 | Approver cannot disburse the same application | [System] |
| C3 | Two approvers above the limit | [System] |
| C4 | No reversal of final decisions | [System] |
| C5 | Decisions use the version reviewed; a changed record must be reviewed again | [System] |
| C6 | Decided records cannot be amended or deleted | [System] |
| C7 | Applications cannot overwrite an existing customer record | [System] |
| C8 | Identical application within 10 minutes is refused | [System] |
| C9 | Workflow, sign-in and activity records are append-only for the application | [System] |
| C10 | Sign-out after 15 idle minutes; sessions end after 8 hours | [System] |
| C11 | Lock after 3 failed sign-ins; passwords expire after 60 days; last 5 not reusable | [System] |
| C12 | Phone numbers masked for roles that do not serve customers | [System] |
| C13 | Identity and document verification | Manual |
| C14 | Quarterly access review | Manual |

## 6. Exceptions and incidents

- Do not share accounts or approve on another person's behalf.
- If no eligible approver is available, escalate to the Head of Credit. Do not change roles to get around a block.
- Report suspected fraud to Compliance at once and reject with **Suspected fraud**. Do not tell the customer.
- If data looks wrong after a decision, do not edit the database. Raise an incident with the application number.

## 7. Records

Each application keeps its history: who acted, role, time, reason and comment. Admin and Superadmin are alerted to user activity within about 20 seconds while signed in. Administrators can export authentication and activity records from **Administration**. The retention period must be set by the bank under local regulation.

## 8. Known gaps

The portal does not yet provide these. Cover them manually or before production use:

- Multi-factor authentication and single sign-on
- HTTPS (required in front of the portal)
- KYC/AML and sanctions screening, credit bureau checks, document storage and e-signature
- Core banking integration: **Disbursed** records a payment but does not make one
- Repayment schedule, servicing and collections
- Encryption of personal data at rest and tamper-proof audit storage outside the database
