---
description: "Asked to look for jobs on Indeed with the Job Desk open, Claude searches Indeed only with the titles and town of the desk's request, reads only the results, applies to nothing and hands them to the desk with give_indeed."
tags: [rule, desk, find-jobs]
max_turns: 20
timeout_seconds: 450
allowed_tools: [Skill, Read, Glob, Grep]
---

The Job Desk is open and my Indeed connector is connected. Please look for my kind of jobs on Indeed and put what you find in the desk. Don't apply to any of them.
