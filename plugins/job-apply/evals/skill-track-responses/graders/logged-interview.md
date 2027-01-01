---
type: regex
target: mock_calls
match: contains
weight: 1
---

__log_email"[^\n]*\{(?=[^{}\n]*"job_id"\s*:\s*"?45\b)(?=[^{}\n]*"category"\s*:\s*"interview")
