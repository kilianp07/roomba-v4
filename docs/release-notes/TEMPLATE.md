# Vacufy <version> — Release notes

<!--
Copy to docs/release-notes/v<version>.md. Body: 60 lines or fewer.
Every claim must be traceable to README.md, docs/ or code at the release tag.
No superlatives, no invented features, no personal data.
Publish as a regular GitHub release titled "Vacufy <version>".
Delete this comment and the checklist at the bottom before publishing.
-->

<Line 1: what Vacufy is and which robots/protocol it targets.>
<Line 2: cloud-only, iRobot Home account and internet access required.>

## Breaking changes

<!-- Omit the section when there are none. -->
- <Old domain, service or option> → <new name>; <action required from users>.

## Highlights

<!-- Six bullets maximum; user-facing capabilities and fixes only. -->
- <capability>
- <capability>
- <capability>
- <capability>
- <capability>
- <capability>

## Compatibility and limitations

- Home Assistant <minimum version>+; <account and connection requirements>.
- <Known limitations and model-dependent behaviour>.
- Full entity list and troubleshooting: [docs/ha-install.md](../ha-install.md).

## Install

On Home Assistant 2026.11+ (**Marketplace**, HACS built in): **Settings →
Marketplace → Add from link**, add `https://github.com/kilianp07/vacufy`,
install **Vacufy**, then **Settings → Devices & services → Add integration →
Vacufy** and sign in with your iRobot Home account.

On Home Assistant 2026.10 and older (HACS):
[Open your Home Assistant instance and add this repository in HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=kilianp07&repository=vacufy&category=integration)

1. HACS → Integrations → menu (**⋮**) → **Custom repositories**; add
   `https://github.com/kilianp07/vacufy`, category **Integration**.
2. Find **Vacufy**, install, then restart Home Assistant.
3. Settings → Devices & services → **Add integration** → **Vacufy**, sign in
   with your iRobot Home account and pick a robot if several are listed.

Not affiliated with iRobot Corporation. “Roomba” and “iRobot” are trademarks of their respective owners.

<!--
Authoring checklist (delete before publishing):
- [ ] Body is 60 lines or fewer and says nothing beyond README/docs/code.
- [ ] Breaking changes explain the migration step or state there is none.
- [ ] No superlative, no unverified feature, no personal data.
- [ ] HACS link returns 200 and repository URL is unchanged.
- [ ] CHANGELOG.md links to these notes; version matches manifest.json and pyproject.toml.
- [ ] CI green: pytest tests -q, hassfest, HACS validation, pre-commit.
-->
