# Telegram interface guide

The home menu uses native inline keyboards: paired action buttons and a full-width
help button. The welcome dashboard reads case, evidence and observed-account counts
from SQLite; it does not claim manual observations are live monitoring. Case entry
shows field progress and confirmation before saving. Actions are guarded by private
admin authorization and callback nonces. Expired buttons do not mutate records.

Use My cases or Search to select a case, then choose preview, formats, status, edit,
or confirmed deletion. Add Evidence accepts a file or note. The Dashboard lists
actual data; Monitoring records manual observations rather than making network calls.
Settings displays timezone, privacy information, monitoring limitations and an
actual database-backup action; unavailable controls are described, not simulated.
Home and cancel return to the main menu. No fictitious settings are displayed.

Native Telegram rendering controls light/dark mode and typography. There is no CSS,
custom client or external hosting. Mobile layout and live callback behavior for this
new version remain to be verified. Long text is split into paginated draft views.
