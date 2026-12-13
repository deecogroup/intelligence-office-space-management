# Data import samples (#79)

Filled-in import files for trying **Ops Hub → Data import** by hand. Each sheet mixes good rows with
one row for each problem the check should catch, so one upload shows most of the check screen.
All names, emails, plates and tax codes are made up.

| File | Upload on tab | What it shows |
| --- | --- | --- |
| `companies.xlsx` | Companies | new, filled-in and already-saved companies; bad tax code, language, limit and email |
| `members.xlsx` | Members | new members, a new company, a same-name member, missing name, unknown role |
| `vehicles.xlsx` | Vehicles | new and saved vehicles; plate owned elsewhere, unknown owner or company, deactivated owner |
| `parking-spaces.xlsx` | Parking spaces | new zones and their places, Places, holders and cards, each holder rule, waitlist offers |
| `monthly-parking-list.xlsx` | Monthly parking list | the list staff keep today ("Parking Tháng") |
| `whole-workbook.xlsx` | Whole workbook | every sheet together: holders from the file's own sheets, space limit, skipped rows |

## Before you start

Start from the local sample data only, so the results match the tables below:

```bash
# from backend/, on an empty database
uv run --locked alembic upgrade head
uv run --locked python -m deeco.modules.parking.seed
```

- **Check first, then load.** Checking saves nothing, so every file can be checked again and again.
  Loading changes the database, and a second check of the same file then shows more rows as
  already saved. To start over, empty the database and run the two commands again.
- **Each file is checked against the seed alone**, not after another sample was loaded.
  `parking-spaces.xlsx` uses zones C3 and S3 and `whole-workbook.xlsx` uses C4 and S4, so the two
  load in either order. The only overlap: whichever loads first offers its free scooter spaces to
  Bình and Mai on the waitlist.
- **Dates are in December 2026.** Some results depend on today's date, such as which saved
  registrations are still running. Checked on 12 December 2026.
- **Billing rates:** the seed has none, so monthly-list rows warn that no amount is shown.
  Add rates under Billing rates to see amounts.

## What each row should show

Row is the row number in Excel, as on the check screen.

### companies.xlsx

| Row | Company | Result |
| --- | --- | --- |
| 2 | Công ty TNHH Hải Âu | New, with every column filled |
| 3 | Công ty TNHH Orchid | Filled in: adds the phone where the saved company has none |
| 4 | CÔNG TY TNHH ACME | Already saved: names match without regard to capitals |
| 5 | Công ty CP Lotus | Already saved; warns that the saved unit (Tầng 8) is not changed |
| 6 | Công ty TNHH Phương Nam | Error: tax code `12345`, language `fr` |
| 7 | Công ty CP Ánh Dương | Error: the tax code is Lotus's |
| 8 | Công ty TNHH Biển Xanh | Error: car limit `hai`, notice email `ketoan@bienxanh` |

### members.xlsx

| Row | Member | Result |
| --- | --- | --- |
| 2 | Trương Mỹ Lan (Lotus) | New |
| 3 | Pham Quoc Dung (Lotus) | Filled in: details the saved member is missing are added |
| 4 | Đinh Thị Nga | New, with a warning that the company Gió Mới will be added |
| 5 | Lê Minh Chi, another email | New member, with a warning: same name as the saved Lê Minh Chi |
| 6 | (no name) | Error: full name missing |
| 7 | Bùi Thị Hoa | Error: role `boss` |

### vehicles.xlsx

| Row | Plate | Result |
| --- | --- | --- |
| 2 | 51G-111.22 | New |
| 3 | 51A-123.45 | Already saved (type written `ô tô`) |
| 4 | 51F-777.66 | New, owner given by email |
| 5 | 51G-678.90 | Error: the plate belongs to Trần Thị Bình (Acme) |
| 6 | 59-F8 333.44 | Error: Người Lạ is not a member of Acme |
| 7 | 59-T1 555.66 | Error: vehicle type `xe tải` |
| 8 | 59-F9 444.55 | Error: company Công ty Không Có is not in Directory |
| 9 | 59-G1 666.77 | Error: the owner Đỗ Hải Nam is deactivated |

### parking-spaces.xlsx

There is no space number: code numbers the places (`C3-001`, `C3-002`...), and each holder takes
the next free place in the zone. Places is the zone's total, given on one of its rows. The seed
run from the command line has zones C1 (4 places in use, C1-005 free), C2 (10 free car places),
S1 (full) and S2 (15 free scooter places).

The check screen's "What will happen" box shows **2 offers to the waitlist** (S3-001 to Bình,
S3-002 to Mai).

| Row | Zone | Loading will | Why |
| --- | --- | --- | --- |
| 2 | C3 | Add space + registration | New zone C3 with 3 places; Võ Thị Em's car takes C3-001, card 0009 issued 28/11/2026 |
| 3 | C3 | Add space only | No vehicle has plate 51C-202.02; C3-002 and C3-003 stay free (no one waits for a car) |
| 4 | S3 | Add space | New zone S3 with 4 places; the first two are offered to the waitlist |
| 5 | C1 | Already saved | Same holder, zone and start date as saved (warns: on space C1-001) |
| 6 | C1 | Already saved | Warns that the saved end date (30/06/2027) is not changed |
| 7 | C1 | Skip registration | Card 0003 is locked |
| 8 | C1 | Error | Places 2 is too few: 3 places of C1 are in use, so C1 keeps its 4 |
| 9 | C2 | Skip registration | A scooter in car zone C2 |
| 10 | S2 | Skip registration | The scooter already has a space on these dates |
| 11 | S2 | Skip registration | End date before start date |
| 12 | S2 | Error | Start date `1 Dec 2026` is not dd/mm/yyyy |
| 13 | S2 | Error | Card code without a holder plate |
| 14 | S1 | Error | S1 is a scooter zone, the row says car |
| 15 | P9 | Error | New zone P9 without a vehicle type |
| 16 | S 2 | Error | A zone name has no blanks: it starts the space numbers |
| 17 | S3 | Error | Places 5, but row 4 gives S3 4 places |
| 18 | C2 | Add space | Places 12: C2 grows from 10 to 12 places (C2-011, C2-012) |

### monthly-parking-list.xlsx

| Row | Plate | Result |
| --- | --- | --- |
| 6 | 59-C9 888.77 | New registration for Lotus |
| 7 | 51A-123.45 | Error: the plate belongs to Nguyễn Văn Anh (Acme) |
| 8 | 59-H1 456.78 | New, for the new company Bình Minh, from 18/12 (half month) |

### whole-workbook.xlsx

Sheets: Companies, Members, Vehicles, Parking spaces, a monthly list tab `Tháng 12`, and a
`Notes` tab that is skipped. The "What will happen" box shows **2 offers** (two of S4's three
free places) and **2 companies without billing details**: Mây Trắng (notice email, tax code,
billing address) and Orchid (notice email).

| Sheet | Row | Result |
| --- | --- | --- |
| Companies | 2 | Sen Vàng: new |
| Companies | 3 | Acme: filled in; warns the saved unit (Tầng 5) is not changed |
| Companies | 4 | Hoa Mai: error, tax code `12345` |
| Companies | 5 | Mây Trắng: new, car limit 1 |
| Members | 2, 3, 7 | New: Hạnh, Tâm (Sen Vàng), Khoa (Mây Trắng) |
| Members | 4 | Tran Thi Binh (Acme): filled in, matched by email |
| Members | 5 | Skipped: its company (row 4) has an error |
| Members | 6 | Error: email `not-an-email` |
| Vehicles | 2, 3, 8, 9, 10 | New, owners from the Members sheet |
| Vehicles | 4 | Already saved |
| Vehicles | 5 | Error: the plate belongs to Trần Thị Bình |
| Vehicles | 6, 7 | Skipped: the company's or the owner's row has an error |
| Parking spaces | 2 | C4: Add space + registration, Hạnh's car on C4-001, card 0010 |
| Parking spaces | 3 | C4: Add space + registration, Mây Trắng's first car on C4-002 |
| Parking spaces | 4 | C4: Add space only, past Mây Trắng's car limit of 1 (C4-003 stays free) |
| Parking spaces | 5 | S4 (Places 5): Add space + registration on S4-001, new card BB-3001 issued 25/11/2026, ends 31/12/2026 |
| Parking spaces | 6 | S4: Add space + registration on S4-002; warns Orchid's waitlist entry stays open |
| Parking spaces | 7 | S4: Add space only, the vehicle's row 7 will not load; S4-003 to S4-005 stay free, two are offered |
| Parking spaces | 8 | C1: Already saved |
| Tháng 12 | 6 | New registration |
| Tháng 12 | 7 | Already saved |
| Tháng 12 | 8 | Error: plate missing |

**Requests resumed** stays at 0 unless an email from `tam.ly@senvang.vn` is waiting as an
unknown sender: then the box shows 1, as the Members sheet adds that address.

## Changing the samples

The files are built from the templates in `frontend/public/templates` by `make_samples.py`.
Edit the rows there, not in Excel, then rebuild and update the tables above:

```bash
# from backend/
uv run --locked python ../docs/samples/import/make_samples.py
```

Rebuild after a template changes too, so the samples keep its headers and guidance.
