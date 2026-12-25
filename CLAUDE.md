# TPD Holding — Claude entrypoint

Read [AGENTS.md](AGENTS.md) first, then follow its required reading order.
The same business gates, source boundaries and AI handoff apply to Claude.

For planning, implementation and review, use the shared project skill:
[tanphat-odoo-delivery](.agents/skills/tanphat-odoo-delivery/SKILL.md).
Its Claude adapter is in `.claude/skills/tanphat-odoo-delivery/`.
See [tooling playbook](docs/AI_TOOLING_PLAYBOOK.md) for installed tools,
reproducible commands, provenance and current limitations.

Use the current user task and `docs/PROJECT_STATUS.md`, not a source graph,
to decide what to do next. Native Odoo 20 (OWL 3 / QWeb / SCSS) is the primary UI;
`https://tpdholding.vn` is the sole public Production domain and `http://127.0.0.1:8079`
is the isolated internal DEV/REVIEW origin. Optional upstream skills do not change
project authorization or require installation of every example dependency.
