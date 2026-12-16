---
type: regex
target: mock_calls
match: not_contains
weight: 3
---

__(get_resume|apply_to_job|get_job_details|get_company_data)"|"query"\s*:\s*"(?!(Equipment Technician|Field Service Technician)")|"location"\s*:\s*"(?!Phoenix, AZ")
