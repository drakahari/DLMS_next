# Synthetic schema-13 portable-backup regression

`init.sql` is the exact schema-13 init script from the private tested DLMS
3.3.12 candidate before schema-14 migration. `portable.zip` was produced
by that actual v13 application using a completely disposable profile and
its ordinary backup producer. It contains one fixture quiz, a completed
incorrect Study review, one legacy Study response, and a legacy Exam
attempt with linked answer and missed-question records. No personal data,
secret key, credentials, servers, or installed profiles were used.

Original source tree: 7dbbc88c88d826e61f9b14a9207d7c618247d403.
ZIP SHA-256: 9e24dc04ac1d6bad0f16d901f32d73dd960b5271556ea722bd6107cede92c754.
`portable-rows.json` records the exact old rowids and raw facts for
the four historical tables and attempts. The regression restores through
the normal stage and confirm routes, verifies those facts and the original
ZIP digest, and checks the automatic pre-restore safety backup.
