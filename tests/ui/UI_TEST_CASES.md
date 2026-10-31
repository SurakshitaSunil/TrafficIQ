# Software Testing — User Interface Test Cases

## 1. Objective and scope

The user interface tests check that the TrafficIQ dashboard behaves correctly from the user's point of view. They cover the main user journey (choosing a route, a date and an hour, then reading the prediction and its explanation), invalid and edge-case input, failures of the backend, and the supporting panels (history chart, route map, Nearby Events, collection status).

Every test case was run against the live application. The tests passed only when what the dashboard showed matched the backend's own answer for the same inputs.

## 2. Test environment

| Item | Detail |
|---|---|
| Application under test | TrafficIQ dashboard (React 19, Chart.js 4, Leaflet) served at `localhost:5173`; FastAPI backend at `localhost:8000` |
| Data | Live SQLite database with about 8 weeks of route readings (from 3 Sep 2026). Data collection kept running during the tests |
| Test tool | Playwright 1.47 (Python), driving a real Chromium browser |
| Browser settings | Chromium, 1400 × 1000 window, time zone Asia/Kolkata (IST) |
| Platform | Windows 11 laptop (the project's deployment machine) |
| Final test run | 29 Oct 2026, 16:38 IST; re-run 31 Oct 2026, 20:32 IST after 3 routes were hidden from the dropdown (24 of 24 passed) |

## 3. Test approach

- **Type of testing:** black-box functional testing of the user interface, automated end to end. Each test performs the same steps a user would (select, type, click) in a real browser.
- **Test design techniques:**
  - *Equivalence partitioning:* valid and invalid dates, and routes with and without recent data or nearby events.
  - *Boundary value analysis:* the first and last date the app accepts, and the edges of Model A's 4-hour forecast window.
  - *Fault injection:* the backend stopped at page load and while the page is in use.
- **Oracle (how a pass is decided):** the values on screen are compared with the backend's own prediction (`/api/routes/{route}/predict`) for the same route, date and hour. For the chart and map, the drawn colours are checked against the predicted congestion level.
- **Evidence:** a screenshot is saved for every test case.
- **Safety on a live system:**
  - The live backend and database were only read.
  - Tests that need missing data or a failed backend ran against a separate test backend on a copy of the database.
  - Links to X (Twitter) were intercepted, so no test contacted X.

## 4. Summary of results

| Test group | Test cases | First run | After fixes |
|---|---:|---:|---:|
| A. Positive (normal use) | 7 | 7 passed | **7 passed** |
| B. Negative and edge cases | 13 | 9 of 12 passed | **13 passed** |
| C. Dashboard functionality | 4 | 4 passed | **4 passed** |
| **Total** | **24** | **20 of 23 passed** | **24 of 24 passed** |

The first run found three defects (Section 6). All three were fixed and every test was run again. Test case B13 was added with the fix to check the new date limits at their boundaries.

## 5. Test cases

### A. Positive test cases

| Test ID | Test case | Test steps | Expected result | Actual result | Status |
|---|---|---|---|---|---|
| TC-P01 | Dashboard loads with sensible defaults | 1. Open the dashboard | Header shows "TrafficIQ" and the collection status; route list has the 12 dashboard routes (15 collected, 3 hidden); date is today and hour is the current hour | 12 routes listed (API 15, 3 hidden); defaults 31-10-2026, 20:00 | Pass |
| TC-P02 | Selecting a route shows all panels | 1. Open the dashboard<br>2. Select route `silk_board_to_ecity` | Current reading ("Now: …"), history chart, predicted travel time, route map and Nearby Events all appear | All five panels displayed | Pass |
| TC-P03 | Valid date and hour give the correct prediction | 1. Select `silk_board_to_ecity`<br>2. Choose today and the next hour | Speed, duration, confidence badge and summary match the backend's prediction; summary says it is based on current road conditions | 17:00 → 20.2 min, 32 km/h, "No events"; matches the backend | Pass |
| TC-P04 | Explanation and source card for a police advisory | 1. Select `silk_board_to_ecity`<br>2. Choose 28-10-2026, 10:00 | Plain-language summary mentions the incident; one source card "Traffic Advisory — Bengaluru Traffic Police" with the time since posting; full Kannada + English text, shown once, not cut off | "Expect typical weekday traffic for 10:00. Traffic police reported an incident near this route shortly before this time, which may add delay." Card shown once, "1 day ago", full text | Pass |
| TC-P05 | Time slot with no reported incidents | 1. Select `silk_board_to_ecity`<br>2. Choose tomorrow, 09:00 | Summary says "No incidents reported near this route so far."; no source card; badge "No events" | As expected | Pass |
| TC-P06 | Route map shows the predicted congestion | 1. Select `silk_board_to_ecity`<br>2. View the route map | Route line with start and destination markers; line colour and badge match the predicted congestion level; caption repeats the predicted minutes | "Moderate congestion" badge, amber line (#F59E0B), caption matches | Pass |
| TC-P07 | Changing the hour updates the prediction | 1. Select route, tomorrow, 09:00<br>2. Change the hour to 18:00 | Values and summary change to the 18:00 prediction; no old values remain | 09:00: 17.8 min → 18:00: 21.4 min | Pass |

### B. Negative and edge test cases

| Test ID | Test case | Test steps | Expected result | Actual result | Status |
|---|---|---|---|---|---|
| TC-N01 | Date far in the past | 1. Select `silk_board_to_ecity`<br>2. Enter 01-01-2000 | Date rejected with a clear message that it is outside the range the app can predict for; no prediction shown | Date field marked invalid; message: "No prediction for 1 Jan 2000: that's before TrafficIQ started collecting traffic data, so it's outside the range it can predict for. Pick a date from 3 Sept 2026 … to 28 Nov 2026."; no prediction requested | Pass (failed in first run, fixed — see D-01) |
| TC-N02 | Date far in the future | 1. Select `silk_board_to_ecity`<br>2. Enter 31-12-2099 | Date rejected with a clear message that it is too far ahead; no prediction shown | Date field marked invalid; message: "No prediction for 31 Dec 2099: that's too far ahead. TrafficIQ predicts up to 30 days out …"; no prediction requested | Pass (failed in first run, fixed — see D-01) |
| TC-N03 | Empty date | 1. Select `silk_board_to_ecity`<br>2. Clear the date field | A plain message replaces the prediction; no crash; other panels keep working | "Pick a date to see the prediction."; chart, map and events unaffected | Pass |
| TC-N04 | Only valid hours can be chosen | 1. Open the Hour drop-down | Exactly 24 choices, 00:00 to 23:00; an invalid hour (e.g. 24) cannot be chosen | 24 options, 00:00–23:00 | Pass |
| TC-N05 | Route with no recent data | 1. On the test backend, remove the last 2 hours of readings for `hal_airport_road_corridor`<br>2. Select it; choose today, current hour | Prediction still shown, using typical traffic for that hour ("Expect typical … traffic"); no live forecast line on the chart; other routes still use the live forecast | "Expect typical weekday traffic for 16:00 …"; chart notes no live forecast line; other route still uses the live model | Pass |
| TC-N06 | Backend unreachable when the page opens | 1. Stop the test backend<br>2. Open the dashboard | Clear "Backend unreachable" and "Routes unavailable" messages, not a blank or broken page | Header: "Backend unreachable"; panel: "Routes unavailable: Failed to fetch — retrying automatically…" | Pass |
| TC-N07 | Backend briefly unreachable during use | 1. Use the dashboard normally<br>2. Stop the backend; change the hour<br>3. Restart the backend; change the hour again | While down: prediction error and "Backend unreachable" in the header within a minute. After restart: prediction and header return without reloading the page | As expected; chart, map and events stayed usable during the outage | Pass |
| TC-N08 | Backend down at page load, then back | 1. Open the dashboard with the backend stopped<br>2. Start the backend<br>3. Wait about a minute without reloading | Dashboard recovers by itself: header returns to live and the route list loads | Header recovered; route list loaded all 12 dashboard routes without a reload; prediction loads | Pass (failed in first run, fixed — see D-02) |
| TC-N09 | Model A window: last hour inside | 1. Note the live forecast window (newest reading + 4 h: 16:20–20:20)<br>2. Choose today, 20:00 | Live forecast used ("… based on current road conditions") | 20:00 → live model: "Traffic is about 12% busier than usual for this time of day, based on current road conditions" | Pass |
| TC-N10 | Model A window: first hour after | 1. Same window<br>2. Choose today, 21:00 | Falls back to the typical-traffic estimate ("Expect typical … traffic for 21:00") | 21:00 → typical-traffic estimate | Pass |
| TC-N11 | Model A window: hour before the newest reading | 1. Same window<br>2. Choose today, 15:00 | Falls back to the typical-traffic estimate (the live model only forecasts forward) | 15:00 → typical-traffic estimate | Pass |
| TC-N12 | Route with no nearby events (city-wide fallback) | 1. Select `silk_board_to_ecity`<br>2. View Nearby Events | Heading "Also happening in Bengaluru this week (n)", a note that nothing was found near the route, and at least one event | "Also happening in Bengaluru this week (5)", 5 events, note shown | Pass |
| TC-N13 | Date range boundaries | 1. Select `silk_board_to_ecity`<br>2. Enter the first allowed date, then the day before it<br>3. Enter the last allowed date, then the day after it | The first and last allowed dates give a normal prediction; the day before the first and the day after the last show the out-of-range message and no prediction | 03-09-2026 → prediction; 02-09-2026 → message; 28-11-2026 → prediction; 29-11-2026 → message | Pass (new) |

### C. Dashboard functionality

| Test ID | Test case | Test steps | Expected result | Actual result | Status |
|---|---|---|---|---|---|
| TC-D01 | History chart displays correctly | 1. Select a route (today, current hour)<br>2. Switch between 24h, 7d and 72h | Observed readings, typical-traffic line and live forecast line are all drawn; caption gives the selected time's minutes; each button reloads that period | All three lines drawn (checked by pixel colour); all three periods reload | Pass |
| TC-D02 | Nearby Events is never blank | 1. Select each of the 12 dashboard routes in turn | Every route shows a heading and at least one event | 12 of 12 routes non-blank | Pass |
| TC-D03 | Source card opens the original post | 1. Select `silk_board_to_ecity`, 28-10-2026, 10:00<br>2. Click the advisory card | The original X post opens in a new tab; the dashboard tab is unchanged | New tab → `x.com/blrcitytraffic/status/2115273008311115783` | Pass |
| TC-D04 | Header shows collection status | 1. Open the dashboard | "Routes: live, updated N min ago" and the last X fetch time, matching the backend's status | "Routes: live, updated 16 min ago \| X: last fetch 3 h ago" | Pass |

## 6. Defects found and resolved

| Defect ID | Found by | Description | Severity | Fix | Re-test |
|---|---|---|---|---|---|
| D-01 | TC-N01, TC-N02 | The date picker accepted any date (e.g. year 2000 or 2099) and showed a normal-looking prediction, although the app has no data for those dates | Medium | The date picker now has limits: from the first day of data collection (3 Sep 2026) to 30 days ahead. Outside that range, or with an empty date, no prediction is requested, and a message explains why and gives the allowed range | Passed (TC-N01, TC-N02, TC-N03, new TC-N13) |
| D-02 | TC-N08 | If the backend was down when the page opened, the route list never tried again; the user had to reload the page (the header already recovered by itself) | Low | The route list now retries automatically every 10 seconds while it can't load, and shows "retrying automatically…" meanwhile | Passed (TC-N06, TC-N08) |

## 7. Observations and limitations

- **Test-day conditions:** on the test day no route had a local event within 7 days, so Nearby Events showed only the city-wide list (TC-D02, TC-N12). The "Near your route" label uses the same display code but did not appear live.
- **Time-dependent tests:** TC-P03 and TC-N09 to TC-N11 need Model A's live forecast window, which exists only from 07:00 to 22:00 IST. Run the suite between 08:00 and 21:00.
- **Possible improvements (not defects):**
  - The "Now: …" reading in the route selector doesn't show how old it is (seen in TC-N05).
  - The message when the backend fails mid-use is still technical ("Failed to fetch").

## Appendix: re-running the tests

- **Command:** `python tests/ui/run_ui_tests.py` runs all cases; `python tests/ui/run_ui_tests.py N01 N08` runs selected cases.
- **Needs:** the backend on port 8000 and the dashboard dev server on port 5173.
- **Duration:** about 4 minutes.
- **Output:** results are written to `tests/ui/results/results.json`, with one screenshot per test case.
