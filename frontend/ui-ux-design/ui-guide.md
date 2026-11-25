# BeBee Parking: Staff App UI Guide (batches 1 and 2)

Draft 26 Nov 2026. Covers login, service requests, approve allocation, change/adjust/cancel, waitlist, fee disputes and the **Ops Hub** (one page with an Operation part for all companies and a Customers part for one company at a time), plus staff roles. Mockups (clickable, 10 screens): https://claude.ai/artifact/5mnRWc4hJPhZiDpARxRpwC

**Naming:** the third top tab is called **Ops Hub** (it was called Admin in earlier drafts and in the Operations App). The staff role called **Admin** keeps its name.

Sources: `docs/channels-data-model.md` (statuses, stall registry), `docs/feature-requirements.md` (US-01 to US-03, US-06 to US-18, US-20, US-22, US-23), `claude/architecture-decisions.md` (staff sign-in). The look follows the existing BeBee Operations App (https://claude.ai/artifact/1i8UMiKkbEDK9yBsKiUCD5). Sample data is invented.

## Principles

1. **One list of words.** Status names, stall reasons and button labels are the only ones used on screen. Devs copy them.
2. **Never rely on color alone.** Every status chip has a text label.
3. **The AI is visible but never the authority.** Summaries and drafts are labelled as AI. Availability, plates, dates, fees and totals come from code.
4. **Staff approve before anything is allocated or sent** (except the two automatic emails). Primary buttons say what will happen.
5. **A stalled request always explains itself** with a fixed guide, and restarts by itself once the cause is fixed.
6. **Blocked actions say why.** A disabled button always has a line beside or above it giving the reason.
7. **Status and request type never look alike.** Status is a filled, square, colored chip. Request type is an outlined, rounded chip with a tag icon and no fill color.
8. **Nothing is deleted.** Records are deactivated or retired, never removed (decided, question 17).
9. **The top bar never leaves the screen.** The header with the main navigation and the account menu stays fixed at the top, on every screen after login.
10. **One page for Ops Hub.** Every Ops Hub area is a section of the same page, switched from the left menu.
11. **The conversation comes first.** On a request, the full customer and staff conversation is the first box.
12. **Scroll bars only when needed.** Pages fit the screen height. A list or panel shows a scroll bar only when its content is longer than the space it has; nothing is set to always scroll, and no page has a fixed height.
13. **Edit in a popup.** Ops Hub forms (add, edit, add cards to stock) open in a popup over the list, so the list stays in place behind it.

## Look (from the Operations App)

- Font Outfit. Body 14 to 15 px, page title 24 px, card heading 16 px semibold.
- Header bar `#1A2B3C` with white text, 52 px high, **fixed to the top** (position fixed, with a 52 px spacer under it); active nav item has a `#5FB3CC` underline. Page ground `#F5F8FA`; cards white with a 1 px `#E1E5E9` border; corners are square (login buttons follow the provider rules, 4 px).
- Primary button `#3C849B` with white text; secondary white with a `#3C849B` border; neutral white with a grey border. Links `#2A6478`. Destructive button `#A8342A` with white text.
- **Status chip** (background, text): red `#FBE4E1` `#7A2018`; amber `#FFF0D1` `#6B4200`; teal `#E4EEF1` `#1F5568`; blue `#E3E9F7` `#26408A`; green `#DDF0E3` `#1F5A33`; grey `#E8ECEF` `#3E4E5C`. Square corners, 12 px semibold.
- **Request type chip**: white background, 1 px navy `#1A2B3C` border, navy text, fully rounded, 12 px medium, small tag icon. A request with no type yet shows "No type yet" with a dashed grey border.
- **Toggle buttons** (quick views, choices such as Scooter or Car): white with a grey border; selected is filled teal `#3C849B` with white text.
- **Form fields**: label above the input, 13 px `#5A6B7A`; input 1 px `#C9D3DB` border; required fields end the label with " *"; hint under the field 12 px grey; error under the field 12 px bold `#7A2018` with the input border `#A8342A`.
- **Popup**: dimmed page behind (`rgba(26,43,60,0.45)`), white panel up to about 1000 px wide, a top line with the section name and a **Close ✕** button, the form on the left and a **Rules** panel on the right.
- Top navigation: **Service requests, Waitlist, Ops Hub**, then the **account menu** on the right.

### Account menu (every screen after login)

The top right shows initials, name and role, for example "TT Thu Trang · Operator ▾". Clicking it opens a small menu: name, email, role chip ("Role: Operator"), how they signed in ("Signed in with Microsoft"), and **Sign out** in red, which ends the session and goes to the Login screen. Clicking the name again closes the menu. Open question 24: should Sign out ask to confirm?

## Login

Staff sign in with **Microsoft Entra or Google**, matched by verified email, only people on the Staff allowed list. No self sign-up, no password, customers never sign in.

| State | Banner | Notes |
| --- | --- | --- |
| Default | none | |
| Session ended | Blue, `role="status"`: "You were signed out. Your session ended. Sign in again and you will return to the page you were on." | Session length not decided. |
| Account not on staff list | Red, `role="alert"`: "This account cannot use BeBee Operations. [email] is not on the staff list. Ask your BeBee administrator to add this email, or sign in with a different account." | Same text for never added and deactivated. |

Both provider buttons are 44 px high and the same width. The Microsoft button uses the official symbol file. The Google button has a dashed empty square where the official Google logo goes; devs add Google's official file or Google's own button. Never redraw or recolor a logo. Google: "Sign in with Google" (https://developers.google.com/identity/branding-guidelines). Microsoft: "Sign in with Microsoft" (https://learn.microsoft.com/entra/identity-platform/howto-add-branding-in-apps).

## Service requests (Main)

Layout, top to bottom: the fixed top bar; a **filter bar** across the full width; then two panels side by side, the **request list** (left, 520 px by default) and the **request detail** (the rest). The page itself never scrolls; each panel scrolls on its own when its content is longer than the panel.

- **Resize:** a thin 3 px divider between the list and the detail can be dragged to make the list 320 to 820 px wide. With the divider focused, the left and right arrow keys move it 20 px.
- **Each row**: request number and age; status chip and request type chip side by side; company; AI summary. The list is sorted newest customer message first. The selected row has a teal left border.
- **Default view:** all types and all statuses.

### Filter bar

One short row: **Search** (number, sender or company), **Request type**, **Request status**, **Overdue only**, **Clear filters**. A line under it: "Showing N of M requests, newest customer message first. Counts in the lists show what the other filter leaves."

**Request type** and **Request status** are drop-down buttons with the same style (teal border, same width). The button text shows the current choice: "All types", a quick view name ("Space requests", "Needs staff"), a single type or status, or a count ("3 of 8 types", "7 of 14 statuses"). Clicking opens a panel:

1. **Quick views (pick one or more)**, a row of toggle buttons with counts. **All** comes first.
   - Request status: **All**, **Needs staff**, **Waiting on customer**, **Closed**, **Stalled**.
   - Request type: **All types**, **Space requests** (New space, Change vehicle, Adjust space, Cancel space), **Billing and cards** (Fee dispute, Card replacement), **Not labelled** (Other, No type yet). These type groups are a proposal (question 25).
2. **Or tick several statuses / types**: a tick list of all 14 statuses or all 8 types, each drawn as its own chip with a count.
3. **Done** closes the panel; clicking outside closes it too.

How selection works:
- From "All", clicking a quick view shows only that group. Clicking another adds it; clicking a lit one again removes it. **All** selects everything again; turning off the last group also returns to everything, so the list is never empty because of a quick view.
- The tick list allows any mix. A quick view lights up when all its members are ticked.
- The two filters are independent: choosing types does not change the status ticks. Counts on each option show what the other filter leaves.

### No match

If the filters match nothing, the list is empty and the detail panel is blank except for a centred message: **"No details to show"**, "No requests match these filters, so there is nothing to open.", and a **Clear filters** button.

### Request detail

Order, top to bottom:

1. **Heading**: request number, status chip, type chip, age; company and sender.
2. **Conversation** (always first). Header "Conversation · N messages · oldest first, newest at the bottom". Inside, one scroll area (up to about 400 px, scroll bar only when needed) holds:
   - every message in time order: customer messages on the left on light grey ("Customer · [email]", time); staff replies on the right on teal ("BeBee · [name]", time); system events as small centred lines (notice sent, forwarded, handled by phone, closed after no answer);
   - the **Reply not sent** banner if the last send failed, with Try sending again;
   - the **AI draft** as a dashed box "Draft reply, not sent · Written by AI, you decide".
   Under the scroll area, always visible: the **action buttons** (primary named for the effect, for example "Review and approve" or "Open fee check"; a second action; Reply by hand; Forward), or a one-line read-only note for waiting and closed requests.
3. **Why this stopped** (only for the four stall statuses): reason, numbered steps, and "When you fix this, the request restarts by itself."
4. **What the AI read**: facts and checks, collapsed by default (Show or Hide).

Not yet built: processing steps strip, member search, Relabel, "Handle manually" note field. The audit history can be a later box under What the AI read.

### Statuses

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

New space, Change vehicle, Adjust space, Cancel space, Fee dispute, Card replacement, Other; "No type yet" before the AI has labelled it. Set by the AI, changeable by staff (Relabel). Not the same as status.

### Stall guide (fixed text, never AI text)

| Status | Why this stopped | What to do |
| --- | --- | --- |
| Unknown sender | Sender not recognised, email not on any company | Check the person works for a member company; add the email under Ops Hub, Customers, Members; or Forward or Close |
| No text | Email has no readable text (image only) | Read the image, reply by hand or ask for text, then Handled manually |
| Not labelled | Email has no BeBee label in the mailbox | Apply the label in Gmail; the request starts within a minute |
| Not authorised | Sender is not allowed to request for the company | Ask the company admin to confirm, then tick "Can request" under Ops Hub, Customers, Members |

## Approve allocation (US-07)

Opened from an AI-draft-ready New space request. Left: **Proposed spaces** table (vehicle, plate, space, start, monthly fee), **Parking cards** needed vs in stock, **Checks before approving**. Right: editable reply and Decision buttons (Approve and send reply, Offer waitlist instead, Ask customer for more information). A car line with no car rate shows "Rate not set"; approval is allowed, the notice waits.

| State | What shows |
| --- | --- |
| Ready | All checks green, Approve on |
| Space taken | Red banner, the taken space is marked, Approve off until another free space is picked |
| No card in stock | Amber banner with link to Parking cards (Ops Hub), Approve off |
| Send failed | Red banner: allocation is approved and held, only the reply is left; Try sending again |

## Change, adjust, cancel (US-10 to US-12)

One screen with three tabs; the AI suggests the first tab.
- **Change vehicle**: choose which vehicle when more than one matches, new plate, vehicle type, effective date. Space, card and fee stay. A change of vehicle type goes through Adjust space.
- **Adjust space**: a free space (new allocation) or none free, which adds the company to the waitlist.
- **Cancel space**: pick the allocation and end date. End on or before the 15th is a half month in the last month. Card marked to collect.

## Waitlist (US-08, US-09)

Tabs Cars and Scooters, ordered by place. Row: place, company, wants, since, status (Waiting, Space free, Offer held). Side panel: free spaces now, and for the selected row Offer space (held 3 days), Offer sent with "They accepted: approve allocation", or Remove from waitlist. The hold length is a setting (Ops Hub, Operation, Rates and settings).

## Fee dispute (US-13 to US-15)

Claim, **Recheck result** table (notice as sent, snapshot, records now) and an outcome box.

| Outcome | What shows | Primary action |
| --- | --- | --- |
| Notice correct | Green; explanation reply | Send reply and close |
| Mismatch | Red; correction panel; reply says a corrected notice is coming | Ask accounting to approve and send reply |
| Cannot tell | Amber; holding reply with a date | Send holding reply and ask accounting |

Staff never edit a sent notice; Accounting approves the corrected one.

## Ops Hub

One page. Left menu, then the content area on the right. The page fits the screen; the menu reaches the bottom.

### Menu

Two parts, divided by a dark line:

**OPERATION** (subtitle "For all companies"). These always show every company and ignore the company picker:
- **Staff allowed list** (count of staff)
- **Rates and settings**
- **Customer companies** (count of companies)
- **Data import** (the one-file migration for all data)

**CUSTOMERS**, with a picker "Choose a customer company" (All companies, or one company). These follow the picker:
- **Members**
- **Vehicles**
- **Parking spaces**
- **Parking cards**
- **Payment notices**

When a company is picked, a teal note under the picker says "The items below show [company] only." with a **Show all companies** link. The counts next to Members, Vehicles and Parking spaces change to that company's numbers (taken from its row in Customer companies, for example Sao Mai Logistics: 142 members, 96 vehicles, 88 spaces). The current item is highlighted with `aria-current="page"`.

What changes when a company is picked:
- **Members, Vehicles, Parking spaces**: only that company's rows; the list title reads "142 members at Sao Mai Logistics" and the footer "Showing 2 of 142 for Sao Mai Logistics". **Add …** opens the popup with the company already filled in.
- **Parking cards**: that company's cards plus cards in stock (stock is shared, so a card can still be issued).
- **Payment notices**: that company's notice; if it has none this month, the detail says "No payment notice for this company this month."

A company can also be picked from **Customer companies**: its popup has a **Manage this company's data** button, which sets the picker and opens its Members.

### Forms (Staff, Rates, Customer companies, Members, Vehicles, Parking spaces)

Each section shows the page title, a one-line explanation and the **Add …** button (Rates and settings has **Edit rates and settings** instead), then the **list**: a full-width table with a title, search box, header row, rows with status chips, and a footer.

Clicking a row or **Add …** opens the **popup**: the form (fields in two columns) with the **Rules** panel beside it, and Save, Cancel, Deactivate or Retire. The row being edited stays highlighted while the popup is open. Close, Cancel and changing menu item shut the popup. After a successful save the popup stays open with the green saved message (question 26).

| Menu item | List columns | Form fields (* required) | Rules shown |
| --- | --- | --- | --- |
| Staff allowed list | Name, Email, Role, Status | Full name *, Email *, Role * (Operator, Accounting, Admin), Active | Anyone not on the list cannot sign in; deactivating signs them out at once; cannot deactivate yourself; always two active Admins; role change applies at next page load |
| Rates and settings | Item, Amount, Applies from, Status | Scooter rate *, Car rate, VAT % *, Card replacement fee *, Free chip-fault window (months), Waitlist offer hold (days), Applies from * | Amber banner "Car rate not set" while the car rate is empty; unsent notices take the new rate; sent notices never change |
| Customer companies | Company, Tax code, Billing email, Members, Vehicles, Spaces, Status | Company name *, Tax code, Billing email *, Billing address, **Logo**, Active | Deactivate stops requests and new notices; history kept; the logo is optional |
| Members | Name, Company, Email, Can request, Vehicles, Status | Full name *, Email *, Company *, Can request, Active | Email is the match key for incoming mail; only "can request" members are acted on |
| Vehicles | Plate, Type, Owner, Company, Space, Card | Plate *, Vehicle type *, Company *, Member (optional) | Plate belongs to one company; changing the type of an allocated vehicle goes through Adjust space; cannot retire while on an allocation |
| Parking spaces | Space, Zone, Type, Status, Allocated to | Space code *, Vehicle type *, Zone, Active | Status is worked out, not typed; cannot retire while allocated; scooters have zone capacity |

**Company logo**: a 56 px square preview (initials in the mockup, a dashed empty square when there is none), **Upload logo** or **Replace logo** and **Remove**, and the file name. Hint: "PNG, JPG or SVG, up to 1 MB, square works best." Where the logo appears is open (question 27).

Form states, the same in every popup:
- **Save with empty required fields:** red banner "Not saved. Fill in the fields marked below." and "[Label] is required." under each field.
- **Saved:** green banner with a section message.
- **Deactivate or Retire:** inline confirm box with the effect in one sentence, a red confirm button and "Keep as is".
- **Email already used (decided, question 19):** "This email already belongs to [Name] at [Company]." with "Open that member" (or "Reactivate that member" if inactive). Vehicles: "This plate is already on [Company]." with "Open that vehicle". The mockup has a small link under the form to preview it.

### Parking cards (US-22, US-23)

Top tiles (in stock per type, active, locked, lost, retired), then two tabs:
- **Stock and cards**: list (number, type, held by, vehicle, status) with a detail panel (history, Lock or Unlock, Replace this card), and the **Add cards to stock** button.
- **Replace a card**: reason (Lost, Damaged, Chip does not work), fee box, new card from stock. Fee 120,000 VND, free for a chip fault within 6 months. The old card is locked at once. The fee goes on the next payment notice.

**Add cards to stock** opens a popup:
- **Card type** * (Scooter or Car toggle), **Received on** *.
- **How do you want to enter the numbers?** * — **A range of numbers** (First card number, Last card number) or **A list, one per line** (a text box for typing or scanning).
- **Note** (optional), for example supplier batch or invoice number.
- A teal preview line: "12 scooter cards will be added: 0441 to 0452. Scooter cards in stock: 4 now, 16 after."
- Primary button with the count ("Add 12 cards to stock"), Cancel.
- **Saved:** green "12 scooter cards added. They are now in stock and can be issued."
- **Number already exists:** nothing is added; red banner "Not added. 2 of these card numbers already exist." and a line naming each one and where it is ("0440 (in stock), 0412 (active, Lotus Design Studio)"). The mockup has a small link to preview it.
- Rules: numbers are unique; new cards start In stock; at most 200 per range; cards are never deleted (a wrong card is retired); stock is shared by all customers.

### Payment notices (US-20)

Month heading, list of notices (company, lines, total with VAT, status: Ready to approve, Blocked: car rate, Held: fee dispute), "Approve and send all ready", and a daily Gmail send count. Detail: lines with proration notes, VAT 10%, snapshot time, Approve and send, Edit lines. Scooter rate 250,000 VND per month plus 10% VAT. A notice with a car line is blocked until the car rate is set.

**Rate changes (decided, question 18):** an unsent notice is updated to the new rate and shows "Rates changed on [date], totals updated"; a sent notice is never changed.

### Data import (decided, question 20), Operation only

One CSV with all data for all companies (a per-company import was tried and removed). Three steps, **Choose file, Check, Done**:
1. **Choose file**: drop area, "Download the sample file", and what the file must look like (UTF-8, column names in row 1, a **record_type** column: company, member, vehicle or space; companies read first). Required columns: company (company, billing_email), member (company, member_name, member_email), vehicle (company, plate, vehicle_type), space (space_code, vehicle_type).
2. **Check (nothing is saved yet)**: tiles per kind with total, to add, already exist, with problems; a table of problem rows; **Import [N] rows**, **Download the error file**, Cancel.
3. **Done**: "Import finished. [N] records were added. Nothing was changed or deleted." with Go to Members, Download the error file, Import another file.

Valid rows are imported, problem rows are left out into the error file; re-running a file never adds a record twice. Admin only.

## Roles (decided, question 12)

| Role | Who | Main job |
| --- | --- | --- |
| Operator | Daily support staff | Work the requests and allocations |
| Accounting | Finance | Send payment notices and approve fee corrections |
| Admin | Manager or system owner | Everything, plus setup and people |

| Area | Operator | Accounting | Admin |
| --- | --- | --- | --- |
| Service requests: read and reply | Yes | Read only | Yes |
| Approve allocation, change, adjust, cancel | Yes | No | Yes |
| Waitlist | Yes | View | Yes |
| Parking cards: stock, lock, replace | Yes | No | Yes |
| Members and vehicles: add, edit, deactivate | Yes | View | Yes |
| Customer companies: edit | Yes | View | Yes |
| Customer companies: add, deactivate | No | No | Yes |
| Parking spaces: edit | View | View | Yes |
| Payment notices: view | View | Yes | Yes |
| Payment notices: approve and send | No | Yes | Yes |
| Fee dispute: recheck and draft reply | Yes | Yes | Yes |
| Fee dispute: approve a correction | No | Yes | Yes |
| Rates and settings | Hidden | View | Yes |
| Staff allowed list and roles | Hidden | Hidden | Yes |
| Data import | Hidden | Hidden | Yes |

Rules: a menu item a role cannot use is hidden; opening it by link shows "You do not have access to this page". A disabled button says why. At least two active Admins. A role change applies at the next page load. Customers never sign in. The mockup shows everything to everyone.

## Accessibility

- Real buttons, links, inputs and labels. Toggles use `aria-pressed`; drop-down buttons and collapsible boxes use `aria-expanded`; the current Ops Hub item uses `aria-current="page"`; the current import step uses `aria-current="step"`.
- Popups use `role="dialog"` with `aria-modal="true"` and a labelled title; Close is a real button.
- The resize divider is `role="separator"` with a label, a value, and arrow-key support.
- The conversation is a labelled region; each message says who wrote it and when in text, not only by side and color. Scrollable areas can be focused and scrolled by keyboard.
- Body text 4.5:1 or better; status never by color alone.
- Error and blocked banners use `role="alert"`; saved and success messages and the no-match message use `role="status"`; the deactivate confirm uses `role="alertdialog"`.
- Leave room for the fixed 52 px top bar when scrolling a field or error into view.

## Differences between the Operations App and v1

- Operations App Admin showed day bookings and a Parking usage tab; v1 is monthly allocations, so those are left out (question 21).
- Operations App had fewer request statuses; v1 has 14.
- Waitlist, cards, notices, disputes, rates, staff list, roles, data import, the company picker and Add cards to stock are new.

## Questions found while designing

Questions marked **Decided** are settled; the rest are open.

1. **Partial reply on Needs info.** The data model moves any customer message on `needs_info` to `needs_review`, but US-06 says it stays "Needs info" after a partial answer. Pick one rule.
2. **Failed send has no status.** Shown as a tag and banner from `outbound_messages`; `list_requests` and `get_request` must return it.
3. **Draft tied to an approval.** On New space with a free space the confirmation is sent on approve. Confirm with US-07 and US-17.
4. **Stalled and Overdue** on the same row: confirm stalled requests also get the Overdue tag (US-18).
5. **Session length** is not decided.
6. **Who manages the staff allowed list.** **Decided:** Admins only. Still needs a user story.
7. **Car rate is unknown.** **Decided:** entered under Rates and settings. The amount is still unknown.
8. **Approve with no card in stock.** The mockup blocks approval. Confirm.
9. **Waitlist hold length** (3 days, a setting) and whether a held space can go to the next person early.
10. **Accounting approval** of a correction. **Decided:** the Accounting role; Admin can also approve.
11. **Half-month rule on cancel**: confirm it applies to cancels as well as starts.
12. **Who may use Ops Hub.** **Decided:** Operator, Accounting, Admin, as in the Roles table.
13. **Filtering API.** Confirm `list_requests` filters by several statuses and several types at once and returns counts per status and per type, each count taking the other filter into account.
14. **Name of "request type".** Check it matches the field name in `docs/channels-data-model.md`.
15. **Type and status filters are independent** (changed from the earlier rule where choosing a type changed the statuses). Confirm.
16. **Default view.** The mockup opens on all types and all statuses. Staff may prefer "Needs staff"; confirm.
17. **Deleting records.** **Decided:** never delete.
18. **Rate change.** **Decided:** unsent notices update, sent never change. Still to confirm: rates versioned by "Applies from".
19. **Email already used.** **Decided:** error with a link to the existing record, never merge.
20. **Bulk import.** **Decided and designed:** one CSV with all data, under Operation only.
21. **Parking usage.** Left out of v1; confirm, or decide what a monthly usage view should show.
22. **Deep links into Ops Hub.** Links such as "Parking cards" on Approve allocation should open the right section (and company). The mockup opens on the first section.
23. **Conversation data.** `get_request` must return the whole thread (customer messages, sent replies, system events) in time order. Decide whether long threads show all or the last N with "show earlier", and whether a staff reply shows who approved the AI draft.
24. **Sign out confirm.** Should Sign out ask "Are you sure?" or sign out at once (as now)?
25. **Request type groups.** The quick views Space requests, Billing and cards, Not labelled are a proposal; confirm or change.
26. **Popup after save.** Stay open with the saved message (as now), or close and show the message on the list?
27. **Company logo.** Only in the staff app (lists, request detail), or also on payment notices and customer emails? Should the company list get a logo column?
28. **Company picker memory.** Should the picked company stay when leaving Ops Hub and coming back, or reset to All companies?

## Still to design

Service requests detail pieces still missing (processing steps strip, member search, Relabel, "Handle manually" note), working search and Overdue only, reports, the "no access" page, and the mobile layout of every screen.
