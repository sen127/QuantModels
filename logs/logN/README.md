# logN Work Item Schema

This document defines the complete **logN** work item schema, including all fields, naming conventions, detailed descriptions, and the recommended model for future PostgreSQL migration.  
All field names use lowercase snake_case.

---

# 1. Core Work Item Schema

These fields belong to the main CSV (or the main PostgreSQL table `logN_items`).

## 1. logN_id  
**Description:** Unique identifier for each work item.  
**Format suggestion:** `{project_code}-{work_type_code}-{counter}`  
**Examples:**  
- `core-bug-003`  
- `pay-feature-012`

No dates included.

---

## 2. department  
Who owns the work at the department level.  
Examples:  
- `engineering`  
- `product`  
- `operations`

---

## 3. team  
Team inside the department.  
Examples:  
- `backend`  
- `mobile`  
- `data`

---

## 4. project  
Project or product name.  
Examples:  
- `payments`  
- `mobile_app`  
- `core_banking`

---

## 5. summary  
One-line description of the work.  
Example:  
`add otp verification to login`

---

## 6. details  
Long explanation including purpose, context, scope, and constraints.

---

## 7. work_type  
Nature of the work.  
Options:  
- `feature`  
- `bug`  
- `tech_improvement`  
- `research`  
- `support`

---

## 8. status  
Where the item is in the pipeline.  
Options:  
- `inbox`  
- `planned`  
- `in_progress`  
- `waiting`  
- `in_review`  
- `done`  
- `dropped`

---

## 9. priority  
Simple 4‑level priority scale.  
Options:  
- `critical`  
- `high`  
- `medium`  
- `low`

---

## 10. logged_date  
Date the item was created.  
Format: `YYYY-MM-DD`

---

## 11. target_date  
Target deadline.  
Format: `YYYY-MM-DD`

---

## 12. completion_date  
When the item reached `done`.  
Format: `YYYY-MM-DD`, empty if not done.

---

## 13. impact_level  
Magnitude of business impact.  
Options:  
- `critical`  
- `high`  
- `medium`  
- `low`

---

## 14. impact_area  
Comma separated high-level impact domains.  
Examples:  
- `revenue`  
- `cost`  
- `risk_compliance`  
- `customer_experience`  
- `internal_productivity`

---

## 15. effort_estimate_hours  
Estimated hours of effort.  
Number.

---

## 16. time_spent_hours  
Actual hours spent.  
Number.

---

## 17. labels  
Comma separated tags for filtering.  
Example: `security, login, otp`

---

## 18. approver  
Person authorized to approve or sign off.  
Example: `vp_engineering`

---

## 19. last_worked_by  
Person who last performed meaningful work.  
Example: `alice`

---

## 20. last_worked_on  
Timestamp of the last meaningful work.  
Format: `YYYY-MM-DD HH:MM`  
*(Time included based on your request — accurate for analytics and change auditing.)*

---

## 21. blocked_by  
Comma separated list of `logN_id` values that block this item.  
Examples:  
- `core-bug-003`  
- `payments-feature-012,core-bug-003`

---

## 22. change_log  
detailes of all the changes being made on the item:
{
  "changed_on": "2026-02-23T14:05:00Z",
  "changed_by": "alice",
  "note": "updated the scheduled ats_weekly script job time from 22:00 to 21:00"
}

---

# 3. CSV Header

```
logN_id,department,team,project,summary,details,work_type,status,priority,logged_date,target_date,completion_date,impact_level,impact_area,effort_estimate_hours,time_spent_hours,labels,approver,last_worked_by,last_worked_on,blocked_by,change_log
```

---

# 4. Summary of Design Philosophy

- `logN_id` is clean, date‑free, deterministic, and brand aligned.
- All time-based fields now include timestamps for accuracy.
- `change_log` *in the main sheet* stores only change IDs.
- Full changes live in the `logN_change_log` table for future scalability.
- UI and analytics will join `logN_items` + `logN_change_log` on `logN_id`.

---

This schema is ready for CSV use today and also fully structured for later PostgreSQL migration and UI integrations.