## Summary / Краткое описание

<!-- Describe what this PR changes and which engineering workflow or bug it addresses. -->

## Related Issue / Связанная задача

Closes #

## Checklist / Чек-лист перед отправкой

- [ ] **Read-only safety:** No `Save`, `Compile`, `Download`, or writes to original Siemens projects / RAW archives.
- [ ] **Clean public data:** No real plant projects, production asset registries, local host paths, or credentials (synthetic fixtures only).
- [ ] **Tests passed:** Relevant tests under `desktop/tests/` and `test_public_distribution.py` pass locally (`QT_QPA_PLATFORM=offscreen`).
- [ ] **UI / i18n (if applicable):** Checked `light`, `dark`, and `hybrid` themes (`980×680` and `1440×900`) and updated `desktop/factory_desktop/locales/*.json` (`test_i18n.py` passes).
