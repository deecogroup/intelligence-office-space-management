# BeBee Parking: Staff App UI Guide (batches 1 and 2)

Draft 24 Nov 2026. Covers login, service requests, approve allocation, change/adjust/cancel, waitlist, parking cards, payment notices and fee disputes. Mockups (clickable, 11 screens): https://claude.ai/artifact/5mnRWc4hJPhZiDpARxRpwC

Sources: `docs/channels-data-model.md` (statuses, stall registry), `docs/feature-requirements.md` (US-01 to US-03, US-06 to US-18, US-20, US-22, US-23), `claude/architecture-decisions.md` (staff sign-in). The look follows the existing BeBee Operations App (https://claude.ai/artifact/1i8UMiKkbEDK9yBsKiUCD5). The Admin screen in the mockups is copied from it unchanged except for the navigation.

## Principles

1. **One list of words.** Status names, stall reasons and button labels are the only ones used on screen. Devs copy them.
2. **Never rely on color alone.** Every status chip has a text label.
3. **The AI is visible but never the authority.** Summaries and drafts are labelled as AI. Availability, plates, dates, fees and totals come from code.
4. **Staff approve before anything is allocated or sent** (except the two automatic emails). Primary buttons say what will happen.
5. **A stalled request always explains itself** with a fixed guide, and restarts by itself once the cause is fixed.
6. **Blocked actions say why.** A disabled Approve button always has a line beside or above it giving the reason.
7. **Status and request type never look alike.** Status is a filled, square, colored chip. Request type is an outlined, rounded chip with a tag icon and no fill color. Wherever both are listed (rows, detail, filters) each list is titled "Request status" or "Request type".

## Look (from the Operations App)

- Font Outfit. Body 14 to 15 px, page title 24 px, card heading 16 px semibold.
- Header bar `#1A2B3C` with white text; active nav item has a `#5FB3CC` underline. Page ground `#F5F8FA`; cards white with a 1 px `#E1E5E9` border; corners are square (buttons on login follow the provider rules, 4 px).
- Primary button `#3C849B` with white text; secondary white with a `#3C849B` border; neutral white with a grey border. Links `#2A6478`.
- **Status chip** (background, text): red `#FBE4E1` `#7A2018`; amber `#FFF0D1` `#6B4200`; teal `#E4EEF1` `#1F5568`; blue `#E3E9F7` `#26408A`; green `#DDF0E3` `#1F5A33`; grey `#E8ECEF` `#3E4E5C`. Square corners, 12 px semibold.
- **Request type chip**: white background, 1 px navy `#1A2B3C` border, navy text, fully rounded, 12 px medium, small tag icon before the text (in rows and detail). A request with no type yet shows "No type yet" with a dashed grey border.
- **Filter buttons**: white with a grey border, 13 px, label plus count. Selected request status buttons are filled teal `#3C849B`; selected request type buttons are filled navy `#1A2B3C`.
- Top navigation: **Service requests, Waitlist, Admin**. User name shown top right.
- **Admin** has a left menu in three groups: **Customers** (Customer companies, Members, Vehicles), **Parking** (Parking spaces, Parking usage, Parking cards) and **Billing** (Payment notices). Parking cards and Payment notices open inside Admin with this menu beside them and Admin highlighted in the top navigation.
- Lists are master and detail: selectable rows on the left or top, detail beside them. At narrow widths the panels wrap under each other.

## Login

Staff sign in with **Microsoft Entra or Google**, matched by verified email, only people on the allowed list. No self sign-up, no password, customers never sign in.

| State | Banner | Notes |
| --- | --- | --- |
| Default | none | |
| Session ended | Blue, `role="status"`: "You were signed out. Your session ended. Sign in again and you will return to the page you were on." | Session length not decided. |
| Account not on staff list | Red, `role="alert"`: "This account cannot use BeBee Operations. [email] is not on the staff list. Ask your BeBee administrator to add this email, or sign in with a different account." | Same text for never added and deactivated. |

### Provider buttons

Both buttons are 44 px high and the same width. The Microsoft button uses the official symbol file. The Google button has a **dashed empty square where the official Google logo goes**; the logo is not drawn in the mockup, devs add Google's official file or Google's own button. Never redraw or recolor a logo.

- Google: "Sign in with Google", 14/20 Google Sans Medium, text `#1F1F1F`, border `#747775`. Source: https://developers.google.com/identity/branding-guidelines
- Microsoft: "Sign in with Microsoft", describe it as for "work or school account". Copy exact border, text and font values from https://learn.microsoft.com/entra/identity-platform/howto-add-branding-in-apps when building.

## Service requests (Main)

- **One list, filtered.** There are no tabs. The list is sorted newest customer message first. The selected request opens on the right.
- **Each row**, top to bottom: request number and age; **status chip and request type chip side by side**; company; AI summary. The detail heading shows the same two chips with small "Status" and "Type" labels in front of them.
- **Default view: everything.** All request types and all statuses are selected, so the list shows every request. Staff narrow it with the filters below.

### Filters

One collapsible **Filters** section above the list (Show or Hide toggle). Its header reads "Filters · Status: … · Type: …" so the current selection is visible when it is collapsed. Open by default. Inside are two boxes, each **collapsible on its own** (Show or Hide), then search:

1. **REQUEST TYPE** (navy box). Header shows "All" or "N of 8". A row of toggle buttons: **All**, then one per type, each with a count: New space, Change vehicle, Adjust space, Cancel space, Fee dispute, Card replacement, Other, No type yet. Several can be on at once. Selected buttons are navy.
2. **REQUEST STATUS** (teal box). Header shows the quick view's name when the selection matches one, otherwise "N of 14". **Quick views** as toggle buttons with a count each: **Needs staff**, **Waiting on customer**, **Closed**, **Stalled** (the four stall statuses) and **All**; below them "Or pick statuses", a two-column checklist of all 14 statuses, each drawn as its own chip with a count. A quick view is a shortcut that ticks the matching statuses; the grouping lives in code and the screen does not depend on it. Selected quick views are teal.
3. Search (request number, sender, company), Overdue only, and Company (in the full build).

How the two filters work together:
- **Choosing request types sets the statuses.** When the types change, the status selection changes to the statuses that have requests of those types. Example: choosing Fee dispute alone selects only "AI draft ready" if that is the only status a fee dispute has. Going back to **All** types selects all statuses again.
- **Counts follow the other filter.** The count on each type button is the number of requests of that type with the selected statuses; the count on each status or quick view is the number of requests in that status with the selected types.
- **Quick views light up by themselves** when the ticked statuses equal one (for example, ticking the four stall statuses highlights Stalled).
- Choosing statuses does not change the types.
- A line under the filters says how many requests are shown. If nothing matches, the list is empty and the detail says "No requests match these filters" with a "show all requests" link that resets both filters. A new type or status is just a new button or row.

### Rest of the screen

- Detail order: heading with number, status chip, type chip, age; sender line; **Reply not sent** banner if the last send failed; **Why this stopped** panel for the four stall statuses; what they wrote; what the AI read (facts and checks); draft reply; actions.
- Actions for a request needing staff: primary (named for the effect, for example "Review and approve" or "Open fee check"), Edit draft, Reply by hand, Forward. Waiting and closed requests show a one line read-only note.
- "Reply not sent" is a tag and banner based on the send attempt, not a status. Buttons: Try sending again.
- In the mockup the request type buttons, quick views, status checkboxes and the collapse toggles work; search and Overdue only are drawn but do not filter. The counts and the type-to-status rule use the 12 sample requests.
- Not yet built in this version of the mockup (was in batch 1): processing steps strip, history, member search inline, Relabel, "Handle manually" note field. These remain in the requirements; add them to the detail panel when the screen is built.

### Statuses

The quick view column shows which preset includes the status. It is not a field on the request.

| Status code | Label | Quick view | Chip |
| --- | --- | --- | --- |
| `new` | New | Needs staff | Grey |
| `unknown_sender` | Unknown sender | Needs staff, Stalled | Red |
| `no_text` | No text | Needs staff, Stalled | Red |
| `not_labelled` | Not labelled | Needs staff, Stalled | Red |
| `not_authorised` | Not authorised | Needs staff, Stalled | Red |
| `needs_review` | Needs review | Needs staff | Amber |
| `ai_draft_ready` | AI draft ready | Needs staff | Teal |
| `needs_info` | Needs info | Waiting on customer | Blue |
| `waiting_for_reply` | Waiting for reply | Waiting on customer | Blue |
| `sent` | Sent | Closed | Green |
| `handled_manually` | Handled manually | Closed | Grey |
| `closed_no_reply` | Closed, no reply | Closed | Grey |
| `forwarded` | Forwarded | Closed | Grey |
| `closed` | Closed | Closed | Grey |

### Request types

The kind of thing the customer is asking for, set by the AI when it labels the request and changeable by staff (Relabel). Not the same as status, which says where the request is in the process. Types: New space, Change vehicle, Adjust space, Cancel space, Fee dispute, Card replacement, Other. Before the AI has labelled it, the request has no type and shows "No type yet".

### Stall guide (fixed text, never AI text)

| Status | Why this stopped | What to do |
| --- | --- | --- |
| Unknown sender | Sender not recognised, email not on any company | Check the person works for a member company; add the email under Admin; or Forward or Close |
| No text | Email has no readable text (image only) | Read the image, reply by hand or ask for text, then Close request |
| Not labelled | Email has no BeBee label in the mailbox | Apply the label in Gmail; the request starts within a minute |
| Not authorised | Sender is not allowed to request for the company | Ask the company admin to confirm, then tick "Can request" under Admin |

The real registry has more reasons (for example member deactivated, AI timeout); the screen shows the registry text for the stored `status_reason`.

## Approve allocation (US-07)

Opened from an AI-draft-ready New space request. Left: **Proposed spaces** table (vehicle, plate, space, start, monthly fee), **Parking cards** needed vs in stock, **Checks before approving**. Right: editable reply, Decision buttons (Approve and send reply, Offer waitlist instead, Ask customer for more information).

Allocations start on a date and run month by month until cancelled. A car line with no car rate shows "Rate not set"; approval is allowed, the notice waits.

| State | What shows |
| --- | --- |
| Ready | All checks green, Approve on |
| Space taken | Red banner, the taken space is marked, Approve off until another free space is picked |
| No card in stock | Amber banner with link to Parking cards (Admin), Approve off |
| Send failed | Red banner: allocation is approved and held, only the reply is left; Try sending again |

## Change, adjust, cancel (US-10 to US-12)

One screen with three tabs; the AI suggests the first tab.
- **Change vehicle**: choose which vehicle when more than one matches (amber warning), new plate, vehicle type, effective date. Space, card and fee stay; it is still one allocation. A change of vehicle type must go through Adjust space.
- **Adjust space**: current spaces, asked change. Result is either a free space (new allocation) or none free, which adds the company to the waitlist and tells them their place. A move to another space ends one allocation and starts another.
- **Cancel space**: pick the allocation, end date. Fee rule shown: end on or before the 15th is a half month in the last month. Card marked to collect.

## Waitlist (US-08, US-09)

Tabs Cars and Scooters, one list per vehicle type, ordered by place. Row: place, company, wants, since, status (Waiting, Space free, Offer held). Side panel: free spaces now, and for the selected row either Offer space (held 3 days), Offer sent with the hold date and "They accepted: approve allocation", or Remove from waitlist. A held space is not counted as free. The hold length is a setting.

## Parking cards (US-22, US-23), Admin, Parking group

- Top tiles: in stock per type, active, locked, lost, retired.
- **Stock and cards** tab: list (number, type, held by, vehicle, status) with a detail panel (history, Lock or Unlock, Replace this card). Add cards to stock button.
- **Replace a card** tab: reason (Lost, Damaged, Chip does not work), fee box, new card from stock. Fee is 120,000 VND, free for a chip fault within 6 months of issue. The old card is locked at once. The fee is added to the next payment notice.

## Payment notices (US-20), Admin, Billing group

Month heading, list of notices (company, lines, total with VAT, status: Ready to approve, Blocked: car rate, Held: fee dispute), a batch button "Approve and send all ready", and a daily Gmail send count. Detail shows each line with its proration note (start or end on the 15th or before: full month; after: half), VAT 10%, snapshot time, Approve and send, Edit lines. Scooter rate 250,000 VND per month plus 10% VAT. A notice with a car line is blocked until the car rate is set in Admin.

## Fee dispute (US-13 to US-15)

Claim, **Recheck result** table (notice as sent, snapshot, records now) and an outcome box.

| Outcome | What shows | Primary action |
| --- | --- | --- |
| Notice correct | Green; explanation reply | Send reply and close |
| Mismatch | Red; correction panel (was, should be, credit, accounting status); reply says a corrected notice is coming | Ask accounting to approve and send reply |
| Cannot tell | Amber; snapshot missing or records changed; holding reply with a date | Send holding reply and ask accounting |

Staff never edit a sent notice; accounting approves the corrected one. The customer's next notice stays held until the dispute is closed.

## Accessibility

- Real buttons, links, inputs and labels. Selected rows and filter buttons use `aria-pressed`; collapsible filter sections use `aria-expanded`.
- Body text 4.5:1 or better; status never by color alone.
- Failed-send, blocked and error banners use `role="alert"`; the session-ended notice uses `role="status"`.

## Differences found between the Operations App and v1 requirements

- Operations App Admin has day-based usage and day-booking style data; v1 is monthly allocations with start and end dates. The Admin tabs in the mockup are copied as is and need a review pass (Companies, Members, Vehicles, Spaces, and a usage tab that may not be needed).
- Operations App request statuses are fewer than the 14 in v1. The Service requests screen was rebuilt to the 14.
- Operations App has no screens for waitlist, cards, notices or disputes; these are new.

## Questions found while designing

1. **Partial reply on Needs info.** The data model moves any customer message on `needs_info` to `needs_review`, but US-06's test says it stays "Needs info" after a partial answer. Pick one rule.
2. **Failed send has no status.** Shown as a tag and banner from `outbound_messages`; `list_requests` and `get_request` must return it.
3. **Draft tied to an approval.** On New space with a free space the confirmation is sent on approve, so the primary button is "Review and approve", not Send. Confirm with US-07 and US-17.
4. **Stalled and Overdue** on the same row: confirm stalled requests also get the Overdue tag (US-18).
5. **Session length** is not decided.
6. **Who manages the staff allowed list** has no story; the login screens say to ask the BeBee administrator.
7. **Car rate is unknown.** Notices with car lines are blocked. Decide who sets the rate and where (Admin).
8. **Approve with no card in stock.** The mockup blocks approval. Confirm that staff may not approve and issue cards later.
9. **Waitlist hold length** (3 days shown) and whether a held space can go to the next person early.
10. **Accounting approval** of a correction: who is accounting in the app, and is it a role or an email approval outside the app?
11. **Half-month rule on cancel** (14 Dec shown as half month): confirm the rule applies to cancels as well as starts.
12. **Who may use Parking cards and Billing.** They sit under Admin; confirm whether every staff user sees Admin or only some roles.
13. **Group stored or derived.** The channels data model stores a fixed group per status. The UI now treats groups as filter presets; confirm the API keeps filtering by status (and optionally group) and that `list_requests` returns counts per status and per request type, each count taking the other filter into account.
14. **Name of "request type".** The UI says "Request type"; check it matches the field name in `docs/channels-data-model.md` and the stories so the same word is used everywhere.
15. **Type picks the statuses.** In the mockup choosing a request type resets the status filter to the statuses that exist for it. In the real app decide whether that should use the statuses present in the data now, or a fixed list of statuses each type can ever have.
16. **Default view.** The mockup opens on all types and all statuses. Staff may prefer to open on "Needs staff"; confirm.

## Import parking list (#26, batch 4, proposed for review)

Mock: the four "Import parking list" boards at the end of `ui-ux-template.html`. Admin, Customers group, opened by the "Import from spreadsheet" button on Customer companies, Members and Vehicles (batch 3). One file fills all three lists, so it is one screen.

- **Steps:** 1 Upload the file, 2 Check the rows, 3 Load into Directory. Step 2 saves nothing; Load asks for confirmation and repeats what will be added.
- **Upload:** .xlsx only, up to 5 MB and 2,000 rows, the "Parking Tháng" sheet of the monthly template. A file that cannot be read shows a red banner with the reason, and Check file stays disabled.
- **Check results:** tiles (rows read, companies, ready to load, rows with errors, rows to check), filter buttons (All rows, Errors, To check), then one card per company with its rows. Rows without a company get their own card.
- **Error** (red, blocks the whole company): missing company, owner or plate; plate not in the Vietnamese format; plate twice in the file; plate held by another member; not exactly one vehicle type; bad date or a period outside the month; company deactivated.
- **Check** (amber, never blocks): Tính phí does not match the dates, VAT or total wrong or blank, amount differs from the other rows of the same type, start or end on the 15th.
- **New / Existing tags** on owner and plate show what Load will add.
- **All or nothing per company.** A company with an error row is skipped; the others load. Uploading the corrected file again is safe: loaded rows are matched and not added twice.
- **Loaded:** result per company (Loaded, Skipped), the history entry, and a reminder that new members have no email (the list has no email column).
- **Not saved by the import yet:** card codes (Mã thẻ) and parking periods (Parking, later). Amounts are only checked; notices are calculated from the rates.
- **Half-month rule:** follows the monthly list template. Start on or before the 15th = full month, after = half month. End on or before the 15th = half month, after = full month. (The batch 3 Rates hint "Half month is charged for a start or end after the 15th" does not apply to end dates.)
- **Language:** import messages follow the staff app language.

## Still to design

Admin forms (add company, member, vehicle; zone with its name, vehicle type and places, where code numbers the spaces B1-001 and the Parking spaces page is read only; staff allowed list; car and scooter rates), reports, and the mobile layout of every screen.
