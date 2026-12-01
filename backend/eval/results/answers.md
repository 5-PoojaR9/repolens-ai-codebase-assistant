# Answer evaluation (2026-11-29)

Chat model: `groq`, search ranker: `ltr`. 6/6 questions answered.

| Repo | Mode | Question | Facts | Cites right file | Valid citations | Tools | Seconds |
|---|---|---|---|---|---|---|---|
| demo-buggy-shop | ask | How is the password checked when a user logs in? | 100% | yes | 100% (1) | 1 | 2.9 |
| demo-buggy-shop | bugs | Find bugs in shop/ | 86% | yes | 100% (6) | 3 | 6.7 |
| click | ask | How does click decide which pager program to use? | 100% | no | - (0) | 5 | 109.1 |
| click | explain | Explain Context.lookup_default | 100% | yes | 100% (1) | 3 | 4.2 |
| VSM 1 | ask | How are user passwords stored in this app? | 100% | yes | 100% (6) | 5 | 27.7 |
| VSM 1 | ask | What happens when an admin schedules a service for a vehicle? | 100% | yes | 100% (4) | 1 | 92.6 |

**Averages:** facts 98%, right file cited 5/6, valid citations 100%, 41 s per answer.

## Facts the answers missed

- demo-buggy-shop / Find bugs in shop/: passwords are hashed with MD5, which is too weak for passwords
