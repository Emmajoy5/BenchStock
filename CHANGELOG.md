# Changelog

## v5.8.0: supervision

13 December 2026.

For a lab where somebody is supervising somebody else: a student, a project
student, a new technician. It hangs off the project, which was already the
right container, rather than inventing a parallel one. The project's owner is
the supervisor; members who can edit are the people doing the work.

- **A plan.** The person doing the study writes it out: the aim, the question
  or hypothesis, the approach, what should come out of it, and the dates it
  runs between. One statement, rewritten as the study changes, with who wrote
  it last and when. The progress list is the diary; this is the current
  statement of what the work is.

- **Assignments.** A supervisor sets work with a due date and whose it is;
  whoever is doing the work can add their own, and the form puts their name in
  by default. Each one is to do, in progress, blocked or done, and can be
  marked a milestone. Only the person it belongs to, or the supervisor, can
  move it. Anything of yours that is not done shows on your home page, with
  the late ones marked, and can be moved along from there.

- **Comments.** On the project, or on one assignment. Anybody on the project
  can write one, viewers included, because supervision that cannot be answered
  is not supervision. You can delete your own; the supervisor can delete any.
  Removing an assignment removes its comments with it.

An archived project takes no new plan, work or comments, and its assignments
drop off the home page. Deleting a project clears all of this with it.

## v5.7.0: storage beyond freezers, work in progress, and data on the record

13 December 2026.

- **Storage is no longer a freezer.** A unit can be a -80 or -20 freezer, a
  fridge, liquid nitrogen, an incubator, a growth room, room temperature, a
  cabinet or shelf, a desiccator, formalin, ethanol, another preservative, a
  dry or pinned collection, or a herbarium press. A plant line or an insect
  collection no longer has to pretend it lives in a freezer. "Freezer" in the
  forms and reports is now "storage unit", and "Room" is "Lab or room", so a
  unit can be found as the micro lab fridge or the chemistry lab freezer.

- **Extraction kits.** A DNA or RNA extract records the kit's name, supplier,
  catalogue number and lot, which is what a repeat or a query about a bad
  batch actually needs.

- **BLAST at NCBI.** A sequence on a record opens NCBI's own BLAST form with
  the sequence already in it, in a new tab. The search runs at NCBI, started
  by the person, not by BenchStock in the background.

- **Brewing relevance is gone.** The strain form no longer asks for
  attenuation, off-flavour or a spoilage score: the tool is not specific to
  brewing, and those fields meant nothing to a plant line or an insect
  collection. The AI relevance scoring went with them. Values already recorded
  stay in the database and in the data export.

- **Any lab image, not only plates.** An image says what it is: culture plate,
  gel or blot, microscopy, instrument readout, sample or specimen, equipment
  or setup, other. A culture plate still gets the dish crop, the coverage
  estimate and the 3D relief; the rest are kept as they are.

- **Sequence data on the record.** An assembly, an annotation or a reference
  sequence can be uploaded and kept in BenchStock, up to 25 MB
  (`SEQ_UPLOAD_MAX_MB`), with the SHA-256 worked out on upload rather than
  typed, and downloaded again later. Raw reads are unchanged: a run is
  gigabytes, so it stays a path and a checksum pointing at wherever the lab
  keeps it. The file checker now skips anything held here, since the backup
  already covers it.

- **The AI features are hidden until a lab buys its own key.** They are the
  only part that uses a service outside the lab, so with no
  `ANTHROPIC_API_KEY` the "Ask AI" link, the AI search box and the AI QC
  button are no longer shown at all, rather than shown and then refusing.
  Where a message is still needed it says what the feature sends and that the
  key is the lab's own, bought from Anthropic and paid for by the lab. The
  About page and the README say the same.

- **Projects on the go.** The home page lists the active projects with the
  stage each has reached, a rough percentage and the last thing that happened,
  and whoever is doing the work can update it from that page without opening
  the project. Every update is kept, so a project reads as a diary of what was
  done and when, and the project page shows the run of them.

## v5.6.0: a public demo, and a home page that says what wants doing

3 December 2026.

- **A public demo (`BS_DEMO=1`).** The installation holds one lab with example
  records of several kinds, tubes in named positions in two real boxes, one
  record split into three aliquots, and a shared account whose username and
  password are shown on the sign-in page. Everything is wiped and rebuilt every
  few hours (`BS_DEMO_RESET_HOURS`, default 6), sign-up and anything to do with
  accounts, users, join codes, the lab's name, two-factor or the platform
  administrator is turned off, uploads are capped at 8 MB, and a banner on every
  page says the data is public and temporary. Importing, exporting, the recycle
  bin and the storage setup are deliberately left working, because they are
  worth trying and a reset undoes them anyway. Never turn it on for an
  installation holding real work: the reset deletes it.
- **The home page opens by saying what wants doing**, instead of counting
  records: the date, then how many records are due or overdue for a check, how
  many are due within five days, and how many tubes are out past the date they
  were due back, with the records named. A count sends somebody to go and look;
  a name tells them what they are looking for. The figures were all there
  already, except the overdue tubes, which the lab records on every take-out and
  nothing read back.
- **A bar at the bottom of the screen on phones**, holding home, scan, search,
  add and storage. Scanning especially belongs within reach of a thumb: it is
  what somebody does one-handed while the other hand holds a box.
- `test_demo.py`, and checks for the sentence and the bar in `test_app.py`.

## v5.5.1: records are no longer lost when people save at the same moment

- **Two people saving at once kept the same new ID, and one of them lost the
  record.** With six people adding the same species at the same moment, only two
  or three records were saved; the rest got the error page. The database's write
  lock is now taken before the next ID is worked out, so the second save waits,
  sees the first one's ID and takes the next. All six are saved, numbered without
  gaps. The same fix is applied where sequencing records are numbered, where a
  record is split into aliquots, on spreadsheet import and on the example records
  made for a new lab.
- **A save during a long import gave up after five seconds** and the person lost
  what they typed. Saves now wait up to 30 seconds for their turn
  (`DB_BUSY_WAIT_MS`). Signing in writes too, so it waits the same way.
- **Reading and writing at the same time.** The database is switched to
  write-ahead logging on startup, which roughly doubled the work done per second
  in a test with several people saving and reading at once. The setting is kept in
  the database file, so it happens once. A database on a network share cannot use
  it, which is logged and otherwise ignored (the IT guide already says not to put
  it there).
- The error page no longer says "Nothing was lost". It now says that anything
  being saved was not saved, and to check the record before typing it again.
- **requirements-tested.txt**, the exact library versions the test suites last
  passed with, for installs that have to come up the same way every time.
  requirements.txt still asks for "this version or newer".
- `test_concurrent.py` (11 checks), which runs six clients at the same moment and
  holds the database open under a save to check it waits.

## v5.5.0: NCBI lookups

- **Fill in a sequencing record from NCBI.** Type an assembly (GCA_ or GCF_) or
  GenBank accession on the new or edit form and press Fill in. The BioSample,
  BioProject, type, platform, title and the genome's details (organism, taxonomy
  ID, strain, assembly level, length, GC, contigs, contig N50) are filled from
  NCBI. Only empty fields are filled, and nothing is saved until Save.
- **Genome details** are kept on the sequencing record and shown on its page. They
  can also be typed from the lab's own assembly report.
- **Check the accessions exist.** "Look up at NCBI" on a sequencing record checks
  each BioProject, BioSample, SRA run, GenBank and assembly accession, records
  whether it was found, with its title, organism and the date, and flags where they
  disagree: an assembly or run tied to a different BioSample, a different species,
  or an assembly that has been replaced. The result goes into the history and the
  export (`ncbi_checks.csv`).
- **Taxonomy ID onto the strain.** When the genome's taxonomy ID is known and the
  sequenced record has none, one button adds it, with a history entry.
- **A plasmid from GenBank.** On a plasmid (or any record with a sequence), "Fetch it
  from a GenBank accession" fills the sequence, its features and the topology from
  NCBI, up to 2 Mb.
- Lookups use NCBI Datasets and E-utilities, at most three requests a second (ten
  with `NCBI_API_KEY`), remembered for 15 minutes. `NCBI_LOOKUPS=0` turns them off
  for installations without internet access. `python ncbi.py` checks the connection
  from the server.
- Fixed: sequence search missed a match where the stored sequence had an ambiguous
  base (N, R, Y and so on) at that spot.
- `test_ncbi.py` (45 checks), with NCBI replaced by sample answers.

## v5.4.0: what is in the freezer, and where

- **Stock levels.** Each record can hold an amount (tubes, vials, aliquots, plates,
  seeds, µL, mL, mg, g or units) and a low-stock level. "Used one", "Used", "Added"
  and "Counted" buttons on the record page change it, each in the history. The
  amount can't go below zero. The new Stock page lists low stock and everything
  taken out; the home page shows both.
- **Taking a tube out and putting it back.** "Take out" records who has it, what
  for, and when it is due back. Putting it back can record a new position, which
  is checked against the box. Late returns are marked. The storage map shows what
  is out and with whom.
- **Aliquots.** A record can be split into numbered aliquots (`BS-XXX-001/3`), each
  with its own position, which can be given one by one or filled from a starting
  place. Each aliquot is taken out, put back, used up or thrown away on its own.
  Labels print for aliquots too (`/labels?aliquots=1`). Aliquot positions count
  when the app checks for two tubes in one place.
- **Scanning labels.** Scan opens a record from its label with the phone camera
  (where the browser can read QR codes), or from a photo of the label, which the
  server reads. "Take out" and "Put back" modes ask for one confirmation per scan.
  Typing or pasting the ID also works.
- **Box check.** Choose a box, scan or tick each tube found, and finish. Tubes not
  found and tubes found that belong elsewhere are listed, the result goes into each
  record's history, and found records get today's date as last checked.
- **Attached files.** Protocols, certificates, safety documents, gels, agreements and
  other files can be attached to a record, up to 25 MB each
  (`ATTACHMENT_MAX_MB`). Web pages and scripts are refused. Files are stored under
  random names with a SHA-256 checksum, served only to people who can see the
  record, and removed with a reason (kept, marked removed, and in the history).
  They go to the recycle bin with the record.
- **Freezer list for a breakdown.** Storage map > Freezer list prints, or downloads
  as CSV, every tube in one freezer box by box, with owners and what is out, so a
  failed freezer can be emptied quickly. Lab administrators can move a whole box to
  another freezer or rack in one step; each record and aliquot in it is updated and
  the move is in their history.
- **Bulk edit.** Tick records in the catalogue to move them to a project or box,
  set a data category or check schedule, or add or remove a tag. A preview lists
  what will change and what can't, before anything is saved. Only records the
  person can change are touched, and each change is in the history.
- The weekly reminder email also lists what each person has out and the low stock
  in their records. The data export includes `record_aliquots.csv`,
  `record_files.csv` and `box_checks.csv`.
- The camera is allowed for the app's own pages (`Permissions-Policy: camera=(self)`).
  Live scanning needs HTTPS (or localhost).
- `test_stage2.py` (79 checks). The browser checks cover the new pages.

## v5.3.0: a record you can trust

- **Change history** on every record: who changed which field, from what to what,
  and when. Adding, editing, moving, checks, Gram stains, plate photos, links,
  sequences, accessions, storage moves, imports, AI-written notes, deletion and
  restoring all write to it. The record page shows recent changes; the full history
  downloads as CSV; Admin > Change history covers the whole lab with filters.
  Sequencing records have their own history, and their numbers are no longer
  reused. Database triggers stop history rows being changed or deleted. The data
  export includes `change_history.csv`.
- **Recycle bin.** Deleting a record needs a reason and moves it, with its files and
  everything recorded about it, to the bin for 30 days (`RECYCLE_BIN_DAYS`). The
  project owner, the person who deleted it or a lab administrator can restore it;
  an administrator can remove it for good earlier by typing its ID. Deleted IDs are
  never reused. Removing a plate photo, Gram stain, accession or link is recorded
  in the history.
- **Edit conflicts.** The edit page carries a fingerprint of the record. If the
  record changed after the page was opened, the save is stopped (HTTP 409), the
  other person's changes are shown and the typed values are kept.
- **Checks.** Fixed: logging a failed check moved the due date on, so a failed stock
  showed as "not due". Now a failed check stays red until a passing one; the due
  date counts from the last passing check, or the date of a check made before the
  record was entered (new field "Last check before this app", also set by imports),
  or the date stored; no date at all is red. Future dates are refused and a result
  is required. Wrong entries are voided with a reason instead of staying for ever.
  Existing records are recalculated from their logs when upgrading.
- **Reminder emails.** A weekly list of due checks for each person (lab
  administrators: the whole lab; others: projects they own or edit), on a day the
  lab chooses, and an immediate email to the project's owners and the lab's
  administrators when a check fails. Mail waits in an outbox and is retried, so a
  mail server being down loses nothing. Admin > Reminder emails; My account has an
  on/off switch. New `send_reminders.py` for cron (also empties the recycle bin).
- **Backups.** `backup.py --verify` checks each new archive by restoring it into a
  temporary folder. Results go to `backup_status.json` and show on the Admin and
  Platform admin pages, with warnings for an old, failed or unchecked backup. New
  `/health` endpoint for monitoring.
- **Defined storage.** Admin > Storage set-up lists freezers and boxes with their
  sizes. Once a box is listed, the forms pick from the list and check the position
  against the box; records in an older, unlisted place keep it until moved. Typed
  spellings of one place are grouped and can be merged; renaming a box updates its
  records. The storage map shows box sizes, empty boxes and impossible positions.
- Fixed: the edit form wrote the word "None" into empty brewing fields; such values
  are cleared on upgrade. A form shown again after an error now keeps what was typed.
- Fixed: a bulk import could fail with "database is locked" when the signed-in user
  was looked up during the write.
- `test_stage1.py` (99 checks). The browser checks cover the new pages.

## v5.2.0: forgotten passwords

- **Forgot your password?** on the log-in page. A person enters their username or
  the email address on their account. If the account has an address and the server
  can send mail (`SMTP_HOST`, `SMTP_FROM`, `PUBLIC_BASE_URL`), a reset link valid for
  60 minutes is emailed, at most three an hour. Otherwise the lab's administrators
  see the request under Admin > Password help, with a count in the menu. The page
  answers the same way whether or not the account exists.
- **Reset links from an administrator.** "Make reset link" on the Admin page gives a
  single-use link, valid for 24 hours, to pass on in person. The person chooses their
  own password; the administrator never knows it. "Reset password" is now "Set
  password", for when the person is there and cannot use a link.
- A lab's only administrator who is locked out can ask the same way. The request also
  reaches the platform administrator, who can make the link; the lab sees that they
  did. `python reset_password.py USERNAME` makes a link on the server.
- Links are stored only as SHA-256 hashes and work once; a new link cancels older
  ones. Using one changes the password, clears any lockout and ends every other
  sign-in to the account. Two-step sign-in stays on.
- Changing your own password, or an administrator setting one, now also ends the
  account's other sign-ins (each account has a session stamp that changes with its
  password).
- My account has an optional email address, used only for reset links.
- Admin > Recent password resets lists every link made, used, cancelled or expired,
  and every password set by an administrator, with who did it.
- `test_password_reset.py` (64 checks). The browser checks cover the two new pages.

## v5.1.0: beyond microbes

BenchStock now keeps the other stocks a research group has, not only strains.

### Record types

- "Add record" asks what you are adding first. Built-in types: microbial strain,
  plant line, insect stock and cell line; plasmid, oligo or primer, and DNA or RNA
  extract; biological sample and environmental sample. Each has its own fields,
  checked as they are entered (choices, numbers with their ranges, dates, DNA).
- Strains, plant lines and insect stocks are named by genus and species, as before.
  Other types have a name and an ID from their code, such as BS-PLS-0001. New IDs
  start with `ID_PREFIX` (BS by default).
- Plant lines, insect stocks and cell lines have their own regular check
  (germination test, transfer to fresh food, mycoplasma test), due dates and log,
  working like strain revivals. The home page and the "Checks due" page list them all.
- Lab administrators can add their own record types with their own fields
  (Admin > Record types), add fields to them later, and hide built-in types the
  lab does not use.
- The microbe tools (Gram stain, plate photos, colony analysis, 3D models, brewing
  notes) stay on microbial strains and are left off every other type.

### Links between records

- Any record can be linked to another: isolated from, extracted from, derived from,
  made with, contains, or related to. Both pages show the link; a link to a record
  in a project you cannot open says so without naming it.
- A record that others link to, or that sequencing records point to, is not deleted
  until those are removed.

### Sequences

- Plasmids and oligos keep their sequence. A GenBank or FASTA file can be uploaded
  on the record page; GenBank features are kept.
- Plasmid pages draw a circular map with the features and the common enzymes that
  cut once. Oligo pages give length, GC content, reverse complement and melting
  temperature. A FASTA download is on every record with a sequence.
- Sequence search looks through every sequence you can open, on both strands, with
  up to three mismatches, and flags matches that do not pair at the 3' end.

### Samples, catalog, import and export

- Environmental samples are now records, with storage, labels and links like any
  other. Samples from 5.0.0 move across on first start with their old IDs; their
  isolates are linked to them and old addresses still open them. Sequencing records
  point to the record that was sequenced, of any type.
- The catalog filters by type or group of types, shows each record's type and main
  fields, and searches type fields too. Labels print each type's key fields.
- Import takes a "Record type" column (or one type for the whole file) and matches
  each type's fields by name. The export adds one CSV per record type, with the
  type's fields as columns, and the record links.
- New examples for a new lab: a soil sample, its DNA extract and a 16S primer pair.
- `test_records.py` (86 checks) covers types, custom types, links, sequence files,
  search, import and export across projects and labs. The load test adds 1,000
  plasmids and 3,000 primers; a two-mismatch search over them answers in 0.2 s.

## v5.0.0: BenchStock, projects and access codes

### Sequence data and environmental samples

- Sequence records for genomes, amplicons, metagenomes and transcriptomes, each in a
  project and linked to the strain and environmental sample it came from, with the
  extract named. BioProject, BioSample, SRA run, GenBank and assembly accessions are
  checked for format and linked to NCBI; any accession can be searched for.
- Data files are referenced by path, SHA-256 or MD5 checksum and size, and never stored.
  `verify_sequence_files.py` checks the files against their checksums (and with
  `--root` reads nothing outside that folder) and prints checksums to copy in. Nothing
  is submitted to NCBI.
- Environmental samples with the MIxS core fields and the fields of each MIxS package,
  checked as they are entered: ISO dates, decimal latitude and longitude, INSDC country
  names, ENVO terms, pH and numeric fields. Each sample shows whether its MIxS fields
  are complete, and a MIxS sample sheet downloads for BioSample submissions.
- Isolates record the sample they came from; strain and sample pages list their
  sequence records. Samples, sequence records and file references are in the lab
  export, follow the same project access as strains, and keep a project from being
  deleted while they exist.

### Making it robust

- Long lists come in pages: the catalog, sequence records and samples (100 a page), the
  label picker (200) and the storage map (20 boxes). The home page shows the 25 most
  urgent revivals and links to the full list.
- `load_test.py` builds a lab with 50,000 records and checks that every main page answers
  within 2 seconds and stays under 600 KB. They answer within about 0.6 seconds.
- A Content-Security-Policy on every page: scripts only from the app's own files or
  inline blocks with that response's nonce. The inline onclick and onsubmit handlers
  were moved into `static/app.js`.
- Two-step sign-in with authenticator apps, recovery codes, replay protection and
  encrypted secrets; lab administrators can switch it off for a lost phone, and
  `REQUIRE_TWO_FACTOR` can make it compulsory.
- Institution sign-in through OpenID Connect (Entra ID, Google Workspace, Okta,
  Keycloak), with PKCE and full checks of the provider's ID tokens. People link their
  institution account from My account.
- `restore.py` restores a backup after checking it, and keeps the data it replaces.
  `test_backup_restore.py` runs a full backup and restore of a working installation.
- `test_accessibility.py` opens every main page in Chromium at desktop and phone width
  and checks labels, alternative text, names, headings, contrast, focus, sideways
  scrolling, and that the security policy blocks nothing. 170 form fields were given
  proper labels, and three pages that scrolled sideways on phones were fixed.
- Records in an archived project can no longer be changed, as the archive message
  already said.
- After signing in, people return to the page they were trying to open (only pages on
  this site, and never the sign-out page).
- A GitHub workflow runs every test on Linux, Windows and macOS, the load and browser
  checks, and builds and starts the Docker image. The Docker image now uses `PORT` and
  a writable `/data`. `docs/SECURITY_REVIEW_BRIEF.md` is written for an independent
  security review, which has not been done yet.

### Projects and access

- BenchStock, for research groups, developed separately from the Microbial Digital
  Library from this release. The name shown in the app is a setting (`PRODUCT_NAME`).
- Every record now belongs to one project. Anyone can create projects, give them a
  category and a status, and filter the catalog by project and category.
- Access by project code: a colleague enters the 8 character code, the owner approves and
  chooses viewer or editor. Codes can be renewed or switched off.
- Lab administrators see every project in their lab. Other users see only their own
  projects and those shared with them. Records, photos, models, labels, the storage map,
  search, exports and the AI summary all respect this.
- A storage position used by a record in a project you cannot see is still flagged as taken,
  without naming the other record.
- Only a project's owner or the lab administrator can move a record between projects.
- Upgrade: each lab gets a "General" project holding its existing records. Existing users
  keep access as editors, the administrator owns it.
- Wrong project codes: after 5 in 15 minutes an account must wait before trying again.
  The lockout is kept in the database and recorded in the access history.
- Access history: every request, approval, refusal, removal, role change, new or
  switched-off code, rename, status change, hand-over and lockout is recorded with who
  did it, to whom and when. Owners see it on the project page. The app never edits or
  deletes these entries.
- Who can see what (Admin): every project in the lab with its owner, members and roles,
  the lab's access history, and a spreadsheet download.
- Handing a project on: an owner or lab administrator can give a project to another
  person in the lab. The previous owner stays on as an editor while their account is
  active. Deactivating someone who owns projects leads to the access report.
- Archiving a project switches its access code off and turns away pending requests. A new
  code needs the project to be set back to active.
- Storage map: positions used by projects you cannot open are shown as occupied, with no
  details, so nobody stores a tube in a place that is taken.
- Each record has its own data category (public, internal, confidential or restricted)
  and a source (another laboratory, culture collection or supplier, isolated in this lab,
  field or environmental sampling, clinical, online database, or other) with details.
  Both are on the record's forms and page, filter the catalog, and go through import and
  export. Existing records start as internal.
- Security, installation and deployment documents rewritten for BenchStock and projects;
  deploy files renamed (`benchstock.service`, the `benchstock-data` volume). Backups are
  named `benchstock-backup-*`.
- The test suite runs in a temporary data folder and skips the QR checks when the
  optional QR package is missing, instead of failing.
- 666 automated checks in total (4 of them need the optional QR package).

## v4.6.0: A fuller 3D view of the plate

- The 3D viewer now shows a plate rather than a flat disc: a glass Petri dish, a glossy
  agar bed, and colonies drawn the way the strain grows. Smooth or slimy strains appear
  as glossy domes with a few fused satellites, granular strains as heaps of small beads,
  and rhizoid or filamentous strains as branching chains of beads. Small satellite
  colonies are scattered on the agar. The plate now lies flat in the viewer; before, it
  stood on its edge. Colours are illustrative, as before.
- Models built from a plate photo sit inside the same glass dish, with the photo as the
  colour of the surface.
- Cell models are glossier and stand upright.
- A "White background" / "Dark background" button under each viewer switches the
  backdrop (remembered in that browser only).
- The downloadable STL files are unchanged: still a single watertight, printable relief.
- Models made before this version keep their old look until you press "Generate 3D model"
  again (or "Build 3D model" for a photo).
- New file `scene3d.py`. The colony texture PNG is no longer written, since the viewer no
  longer uses it.

## v4.5.2: Light theme and a new landing page

- The whole app now uses a white, light theme (page, cards, forms, calendar picker,
  badges, flash messages), with a deeper teal for links and buttons so text stays easy
  to read. The 3D model viewer keeps a dark background with a soft spotlight, so colony
  and cell models stand out against the white page.
- New landing page: a hero panel with the logo, a one-line summary and two main buttons;
  a statistics strip; the revival table (or an "All clear" note); line-icon action cards
  replacing the emoji tiles, now including a link to the storage map; and a tidier
  "Recently added" list.

## v4.5.1: Clear statements about where data lives

- Footer, About page, Sign up page, Contact page and README now say plainly that
  data is stored on the computer or server that runs the installation. If that is a
  rented or cloud server, the data is in the care of its provider.
- They also say that the authors never receive the data, that the person managing
  the computer or server can open the files directly (including every lab's data on a
  shared installation), and that Contact messages go to the installation's platform
  administrator, not to the authors.
- The footer no longer says the data "stays on your lab's own network", which was not
  true for a server outside the lab.

## v4.5.0: Evaluation questionnaire for research

- The feedback form is now a full evaluation questionnaire. Only the overall
  rating and ease of use are required. Everything else is optional.
  - A. About you and your lab: role, experience, lab type, collection size, team
    size, how long and how often it is used, devices.
  - B. Before and after: how cultures were tracked before, minutes to find and to
    record a strain before and now, hours saved per week.
  - C. What the app caught: mix-ups, overdue cultures, lost strains found, speed,
    errors seen, any data problem and what happened.
  - D. Usefulness of twelve features, with "did not use".
  - E. The ten item System Usability Scale, scored 0 to 100 automatically.
  - F. Likelihood to recommend, plans to keep using it, install or hosted
    preference, best and most frustrating things.
  - Consent to research use, and optional name and email for a follow up.
- When a response is sent, the app records measured usage: strains, strains with a
  location, plate photos, revival checks, days in use and app version.
- Answers are checked. A wrong or out of range answer keeps everything typed and
  explains what to fix.
- The summary page shows the usability score, recommend score, before and after
  averages, feature ratings, the numbers people reported, who answered, and
  written comments.
- Lab admins can download a research ZIP: an anonymous `responses.csv` (only
  consenting responses, or all with a button) and a `data_dictionary.csv`. Names
  and emails are never included, and text that looks like a spreadsheet formula is
  neutralised.
- The questionnaire lives in a new file, `feedback_survey.py`.
- Older feedback keeps working.

## v4.4.4: Clear responsibility and no liability notices

- README: new "Before you rely on it" section. It says that whoever runs an
  installation is responsible for its data, that the authors have no access and
  are not liable for data loss, leaks or wrong records, and what to do about
  backups, passwords, updates and regulated work.
- New `SECURITY.md` with a private way to report a security problem.
- About page: new "Responsibility for the data" card with the same points.

## v4.4.3: Ready to share

- Added an MIT `LICENSE` file, a `.gitignore` that keeps databases, uploads, models,
  `.env` and the secret key out of a public repository, and `.gitkeep` files so the
  upload and model folders exist after a download.
- README: new "How people open it" section (this computer, the same network, or a
  server), plus Licence, How to cite and Feedback sections.
- README: corrected the opening paragraph, which said 3D models come back
  automatically. A 3D model is built from a plate photo when you ask for one.
- README: removed " -- " dash signs from the text.

## v4.4.2: Storage location for every new isolate

- Adding an isolate now requires a freezer or fridge and a box. Rack and position
  are optional but encouraged.
- The Add form also asks for storage format, storage temperature, date stored and
  other location notes, so they no longer have to be filled in later on the Edit page.
- Saving an isolate (new or edited) at a position another isolate already holds
  shows a warning that names the other isolate. The save still goes through.
  Only your own lab's records are compared.
- The Storage page shows a notice at the top with the number of isolates that have
  no location, linking to the list.
- Editing an isolate with the full name left blank keeps the existing name instead
  of failing.
- Existing isolates without a location are not affected. The Edit page still
  allows them to be filled in at any time.

## v4.4.1: Plain wording, no dash signs

- Rewrote text across the app in plain language. No " -- ", em dashes or en dashes
  appear in the visible text of any page.
- Empty values now show "n/a" instead of a dash.
- Corrected the home page: it no longer says 3D models or colony counts happen
  automatically. A 3D model is built from a plate photo when you ask for one, and
  colony counts are entered by a person.
- Sign up, Import, Upload, Labels, Connect, Contact and About wording simplified.
- New test checks the visible text of the main pages for dash signs and fails if
  any page cannot be opened.

## v4.4.0: About and Contact pages

- **About** (`/about`, open to everyone, linked in the menu and footer): what the
  tool does, how data is handled, what it does not do (including that colony
  counts are entered by a person), who can do what, and technical details with
  the version number.
- **Contact** (`/contact`, open to everyone): a message form (question, access
  request for an activation or join code, problem, feature request, other).
  Messages go to the platform administrator's new **Messages** section on the
  Platform admin page, where they can be marked read or deleted. A signed-in
  person's lab and username are recorded from their session, not from the form.
  Basic spam protection: length limits, an address check, a hidden trap field
  and a per-address rate limit.
- **Who to contact** is set in `.env` (`CONTACT_NAME`, `CONTACT_ORG`,
  `CONTACT_EMAIL`, `CONTACT_PHONE`, `CONTACT_WEBSITE`, `CONTACT_NOTE`). Only what
  you set is shown, nothing is shown by default, and website links must be
  http(s).
- Also fixed: dropdown placeholders such as "-- select --" are now "Select".

## v4.3.4: Wording: no more " -- " in the app's text

- Every visible message, page text, heading, window title, form hint and
  console message that used a double hyphen (" -- ") as a dash now uses normal
  punctuation (full stops, commas, colons, brackets, or " | " in page titles).
  Wording is otherwise unchanged. Code comments and the README are untouched.

## v4.3.3: Controlled access: join codes with admin approval, activation codes for new labs

(Replaces the v4.3.2 package, which had join codes but no approval step and no
activation codes for new labs.)

- **The problem:** signing up on a second device created a second, empty lab,
  so data entered there did not appear in the first lab. That is how sign-up
  was designed (every sign-up made a new lab, with no approval), but nothing
  told you, there was no way to join an existing lab, and anyone who could
  reach the install could create a lab.
- **Joining an existing lab:** each lab has a **join code** (Admin > Join
  code). Entering it on the sign-up page ("Joining a lab that already
  exists?") sends a request. The person's account stays **inactive until a lab
  admin approves it** (Admin > Join requests; a count badge shows in the menu;
  Approve or Decline). Until then they can't see anything, and logging in says
  they are waiting for approval. Approved people are regular users. "Make a new
  code" invalidates the old one; codes for suspended labs don't work. A leaked
  code on its own gets nobody in.
- **Creating a new lab (becoming a lab admin) needs an activation code from
  the platform's primary administrator.** The superadmin's Platform admin page
  creates single-use codes (optional note, valid 14 days, can be revoked, and
  shows which lab used each). The sign-up form for a new lab requires one.
  Existing labs are unaffected. Set `REQUIRE_ACTIVATION_CODE=0` in `.env` to
  turn this off for a private, single-user install.
- **Lost superadmin password:** `python reset_superadmin.py` (run on the
  machine hosting the app) sets a new one. Labs and data are untouched.
- Sign-up refuses to create a lab with the same name as an existing one
  (ignoring case and spaces); renaming a lab to another lab's name is refused
  too. Existing installs get a join code for every lab on first start.
- Labs that were already duplicated by mistake are not merged automatically.
  To move data across: sign in as the stray lab's admin, download the ZIP
  export and unzip it, then sign in to the lab you want to keep and import the
  `catalog_flat.csv` file from it (photos and 3D models are not carried over).

## v4.3.1: Fix: 3D viewers blank on Windows

- **Fixed:** on Windows every 3D viewer on a strain page showed an empty dark
  box. Model paths were saved with backslashes (`models\t1-...glb`), which the
  v4.3 file-ownership check and the page template could not read. Paths are now
  stored with forward slashes, the checks accept either form, and **existing
  databases repair themselves on the next start** (restart the app once).
- The 3D viewer script is now bundled in `static/vendor/` instead of loaded
  from the internet, so it works offline and behind firewalls.
- If a viewer cannot load or a model cannot be displayed, the page now says
  so instead of showing a blank box.
- Models open at a closer default camera so they fill the viewer.
- Regression test added for Windows-style stored paths.

## v4.3: Hardened for real use; bulk import; custom fields; structured storage; printable labels

**Security and robustness**
- CSRF protection on every POST (session token in a hidden `csrf_field()`;
  a bad or missing token returns a 400 page instead of acting).
- Brute-force protection on sign-in: an account locks for 15 minutes after
  6 wrong passwords (persisted, so a restart doesn't reset it), plus a
  per-IP limit of 20 sign-in/sign-up attempts per 5 minutes. An admin
  resetting a password clears the lock. The IP limiter is in memory, so run
  one gunicorn worker (documented in the README). `X-Forwarded-For` is only
  trusted with `TRUST_PROXY_HEADERS=1`.
- `FORCE_HTTPS_COOKIES=1` marks the session cookie Secure for use behind an
  HTTPS proxy. `APP_DATA_DIR` moves the database, photos, models and session
  key into one folder.
- Deployment: `wsgi.py` (gunicorn entry point), `Dockerfile` + `.dockerignore`
  with a `/data` volume. **The gunicorn path was run and checked; the
  Dockerfile has not been built or run** (no Docker daemon was available when
  it was written), so treat it as a starting point.
- `backup.py`: one-command, consistent snapshot of the database (SQLite's
  online backup API, safe while the app runs) plus photos, models and the
  session key, with `--keep N` pruning. Restore steps are in the README.

**Bulk import (admin)** -- Admin > Import strains from a file
- Upload a .csv or .xlsx strain list (up to 5,000 rows). Your own column
  names are matched automatically and can be corrected on a preview page
  before anything is saved; a template CSV is provided.
- Handles an "Organism" column holding genus + species + strain, accession
  lists ("NCYC 505; ATCC 18824"), tags, Gram stain wording, day-first dates,
  revival interval/last revival, source labs (created if new), structured
  storage and custom-field columns. Excel files saved as Windows-1252 CSV
  read correctly.
- Rows are validated and reported per row (errors skip the row, warnings
  import it with the bad cell left blank). Likely duplicates -- an accession
  already in your catalog or repeated in the file, or the same
  genus/species/strain -- are flagged and unticked. The import is one
  transaction: if anything fails, nothing is added. Staged uploads are
  private to the lab that made them and deleted after import (or after 24h).
- Imported strains get collection IDs exactly as hand-entered ones do.
- Row numbers in the preview match the spreadsheet's own row numbers.

**Custom fields (per lab)** -- Admin > Custom fields
- Each lab can define up to 30 extra fields (text, number, date, or pick
  from a list). They appear on every strain's add/edit form and page, can be
  filled from an import column, and are included in the data export
  (`custom_fields.csv`, `custom_field_values.csv`). Values are validated by
  type; a bad value is reported and not saved. Removing a field removes its
  values. Fields are never visible to, or editable by, another lab.

**Structured storage**
- Freezer / rack / box / position fields replace guessing at one free-text
  location (the free-text field stays as "other location notes", and older
  records keep showing it). New **Storage** page lists strains by freezer >
  rack > box and flags two strains recorded in the same position.

**Printable labels**
- `/labels`: pick strains (or one box from the Storage page), choose small
  (50x25 mm), standard (70x37 mm) or large (100x50 mm), and print. Each label
  has a QR code to the strain's page, its ID, name, accessions, storage
  position and lab name. Set `PUBLIC_BASE_URL` to the address your team uses
  so QR codes work from phones. New optional dependency: `segno` (labels
  print without a QR if it isn't installed). The QR was checked by decoding a
  rendered label.

**Audit fixes (found by testing the release itself)**
- **Cross-lab file leak (security):** `/uploads/...` and `/models/...` served
  any file to any signed-in user of *any* lab if they knew the filename, and
  model filenames are guessable. Files are now served only when a record
  belonging to the requesting lab points at them (others get a 404).
- **Cross-lab filename collision:** model files were named by collection ID,
  but IDs are only unique within a lab, so two labs with the same ID would
  overwrite each other's models. New model files carry the lab's id
  (`t<lab>-<ID>-...`). Existing files keep working under their old names.
- Deleting a strain or a plate photo now deletes its files from disk (they
  used to be left behind), including a photo's 3D relief.
- **Spreadsheet formula injection:** exports (CSV and Excel) neutralize cell
  text starting with `=`, `+`, `-`, `@` (real numbers like -80 are left alone).
  Matters now that data can arrive from imported spreadsheets.
- Exports are re-importable: the flat catalog now includes storage, media,
  source lab, and one column per custom field, using column names the
  importer recognizes (tested by exporting one lab and importing into a new
  one). The Excel export now includes the custom-field sheets.
- **Large imports:** a 5,000-row import failed with "database is locked" (the
  import opened a second database connection mid-write). Fixed; 5,000 rows
  now import in about a second. Covered by a test.
- **Upgrades:** the upgrade path was tested from real v2.0, v2.1, v3.0 and
  v4.0 databases. Two bugs fixed: an install from before accounts existed
  (v2.x) left every strain in no lab, invisible to everyone -- it now moves
  them into a "Default Lab" and creates a `labadmin` account (password printed
  once at start-up); and an upgraded admin named the same as the platform
  admin (e.g. `superadmin`) crashed start-up -- the platform account now gets
  a free name instead.
- Passwords: minimum 8 characters, not the username, not a well-known password
  (sign-up, admin-created accounts, admin resets). New **My account** page
  lets anyone change their own password.
- Catalog search now also looks at accessions, tags, storage location,
  source lab and custom-field values, and requires every typed word to match
  ("freezer 2 ale").
- Friendly error pages for 403/404/413 (upload too large)/500 instead of raw
  server pages; the 404 is the same whether a record is missing or belongs to
  another lab. Security headers added (nosniff, frame, referrer, no-store on
  private pages, HSTS when HTTPS cookies are on).
- The phone-access page (`/connect`) used a hard-coded `http://<ip>:5000`; it
  now uses the address you're actually using (or `PUBLIC_BASE_URL`). One QR
  library (`segno`) now serves both that page and labels; `qrcode` is no
  longer needed.

**Not done / known limits**
- Not tested on real label stock or a real label printer -- print one sheet
  on plain paper first and adjust the size.
- The catalog is one page: it renders 5,000 strains in about a quarter of a
  second but there is no pagination yet.
- Two people adding strains of the same species in the same instant could
  collide on the next collection ID (one gets an error page and retries).
- No Content-Security-Policy yet (pages use inline scripts and a CDN-hosted
  3D viewer).
- Imports can't update existing strains, only add new ones.

## v4.2: Fixed a real-photo relief bug: handwriting/label text baked in as false growth

- Tested the photo-driven 3D relief (build_plate_replica) against an actual
  plate photo for the first time (a WL Differential Agar plate with a
  handwritten strain label and the manufacturer's printed lot/expiry text
  on it) rather than only synthetic/seed data, and found that dark ink on a
  brightly colored indicator agar was read as colony growth just as
  strongly as the real colonies were: both the handwritten label and the
  printed text showed up as raised ridges in the height map, alongside a
  false halo at the dish's glass rim from its reflection.
- Root cause: `estimate_colony_intensity()`'s color-distance signal had no
  text/line-artifact suppression -- only the separate texture signal did,
  so anything with a strong color difference from the agar (ink, print,
  glare) counted as "colony" regardless.
- Fixed with a shape-based filter (`_keep_blob_like`, shared with the
  existing colony-counting code) applied to the combined signal: a real
  colony forms a compact, well-filled blob, while a pen stroke, printed
  character, or the rim's reflection forms a comparatively thin shape
  relative to its own bounding box, so these are now told apart by shape,
  not just color or texture. On the test plate, this took coverage from a
  misread "moderate growth across much of the plate" down to the correct
  "discrete, low-to-moderate raised colonies," and the handwritten label
  and printed text no longer appear as bumps in the exported model.
- This can under-count a genuinely thread-like/filamentous colony
  morphology, since classical shape heuristics can't always tell that
  apart from a line of handwriting -- noted in `_keep_blob_like()`'s
  docstring.

## v4.1: Realistic procedural 3D colony models

- The default 3D colony model (generated with no plate photo needed) no
  longer renders as one smooth plastic-looking dome. It's now a textured
  cluster of individually shaped, colored colonies scattered across agar,
  built the same way a real photo relief is: a height map plus a baked
  color texture, fed through the same mesh pipeline. Surface granularity,
  edge shape (entire, undulate, rhizoid/spreading), and gloss vs. matte
  finish are now per-species, so, for example, Bacillus subtilis renders
  as dry, wrinkled, spreading colonies while Pediococcus damnosus renders
  as small, glossy, mucoid ones.
- Single-cell models (the sphere/rod/ellipsoid shape per organism) are now
  colored to match the strain's Gram reaction where known -- purple for
  Gram-positive, pink-red for Gram-negative -- rather than a flat beige
  regardless of species.
- Colony layout uses a two-tier scatter (a few well-separated colony
  groups, each itself a small fused cluster of micro-colonies) so the
  model reads as distinct colonies on visible agar instead of one shape
  that fills the whole dish.
- Regenerating a species's model now reproduces the same layout each time
  (a stable seed derived from its collection ID) instead of reshuffling
  on every click.
- Species/strain colors and textures in `shape_config.py` are illustrative,
  chosen so distinct colonies are easy to tell apart, not a claim about a
  specific strain's real-world pigmentation -- except Gram-stain cell
  coloring, which follows the real crystal-violet/safranin reaction.

## v4.0: Multi-lab accounts (one install, many walled-off labs)

**Multi-lab accounts**
- One install can now host more than one lab. Each lab signs itself up at
  `/signup` (lab name, a username/password for its first account, and an
  optional checkbox to include a few example strains) and gets its own
  catalog, completely walled off from every other lab on the install --
  strains, photos, 3D models, revival logs, Gram stains, feedback, exports,
  and AI search/chat context never cross between labs. No approval step: a
  lab is ready to use the moment it signs up.
- Three roles now, not two. **user** and **admin** work exactly as in v3.0,
  just scoped to the lab they belong to -- an admin's export, user list, and
  source-labs list only ever cover their own lab. A new **superadmin** role
  sits above all of that: one platform-level account, not scoped to any
  lab, that sees every lab's name and basic counts on `/superadmin` and can
  suspend or reactivate a lab, but is deliberately kept out of every
  ordinary route -- it can't open a lab's catalog, users, or source-labs
  list even if it tries the URL directly.
- `ADMIN_USERNAME`/`ADMIN_PASSWORD` now bootstrap that one platform
  superadmin on first run, not a lab's admin -- each lab creates its own
  first (admin) account through `/signup` instead. See README "Accounts &
  access" for the full breakdown.
- Collection IDs (`MDL-XXXXXX-NNN`) are now unique within a lab, not across
  the whole install -- two different labs can land on the same code for the
  same genus/species without colliding, since every lookup is scoped by
  which lab is logged in.
- Fresh installs no longer auto-seed example strains (there's no lab to own
  them yet before anyone signs up) -- seeding moved to the opt-in checkbox
  on `/signup` instead.
- Upgrading an existing v3.0 install: on first start, any accounts and
  catalog data from before multi-lab accounts existed are automatically
  moved into a new "Default Lab" tenant, so nothing is lost or orphaned --
  rename it any time from the Admin page.

## v3.0: Accounts & login, admin-only export, structured sample source

**Accounts & access control**
- The app now requires logging in. Two roles: **user** can fully add, edit,
  and delete their own strain/sample records -- revival logs, Gram stains,
  plate images, everything -- exactly as before login existed. **admin** can
  do all of that too, plus the handful of things that affect everyone's
  data or the tool's own configuration rather than one record: downloading
  the full data export (ZIP or Excel), and managing the Users and Labs
  lists (`/admin`).
- Accounts are named and individual, not a single shared password -- an
  admin creates, deactivates/reactivates, and resets passwords for other
  accounts from the Admin page. Passwords are never stored in plain text
  (salted hash, via werkzeug).
- On first run, a bootstrap admin account is created automatically and its
  username/password are printed to the console once. Set `ADMIN_USERNAME`
  / `ADMIN_PASSWORD` in `.env` beforehand to choose your own instead of a
  generated password (see README "Accounts & access").
- Safety guard: the last active admin account can't be deactivated, so the
  lab can never accidentally lock itself out of the Admin page.
- New admin-only Excel export (`/export/xlsx`, one sheet per table) next to
  the existing ZIP-of-CSVs export -- both now require an admin login, and
  both leave out the `users` table on purpose (password hashes never leave
  the app via either export, no matter who's exporting).

**Structured sample source: Lab or Online reference database**
- "Add strain" / "Edit strain" now ask where a sample came from: **Lab**
  (with an admin-curated dropdown of lab names, managed from `/admin`) or
  **Online reference database** (a free-text reference, e.g. "NCBI
  Reference Sequence Database"). Shown on the species page and editable
  like any other field.
- Not in the lab dropdown yet? An admin can add it from the Admin page --
  removing a lab from the list doesn't touch strains already recorded
  against it, it just stops offering that name for new entries.

## v2.1: In-app user feedback questionnaire

- Added a short, in-app feedback form (`/feedback`, linked from the nav bar
  and the landing page) so lab users can tell you what's working and what
  isn't, without leaving the app or needing a separate survey tool.
- Kept short on purpose: two required questions (an overall 1-5 rating
  and how easy the app was to use), plus three optional ones (which feature
  you use most, one thing to improve, and your name if you're open to a
  follow-up). Takes about two minutes.
- Responses are stored in the same local SQLite database as everything
  else -- no external form service, nothing leaves the lab's network.
- `/feedback/summary` shows the average rating, a breakdown of ease-of-use
  answers and most-used features, and the written comments (newest first)
  -- a quick way to see patterns across responses rather than reading one
  submission at a time.
- The `feedback` table is included in the one-click data export (both the
  in-app export and `export_catalog.py`), consistent with every other
  table: your feedback data is never locked into this tool either.

## v2.0: Per-plate media/conditions, multi-plate upload, optional 3D, and date+time on every log

**Gram stain image was missing from the add/edit strain forms**
- Reported bug: picking a Gram stain result on the "Add strain" or "Edit
  strain" page had no way to attach the stain image itself -- that was only
  possible afterward, from the separate "Log a Gram stain" form on the
  species page. Both forms now have an optional micrograph photo field
  (plus stain date/time and, on edit, who performed it) right next to the
  Gram stain dropdown.
- Attaching an image there creates a dated history entry exactly like the
  species-page form does, using the same shared save path, so the two
  routes can't drift out of sync. Saving the form again with no new image
  does **not** create a duplicate history entry -- only the dropdown value
  (the "current result") changes in that case.

**Plates can now record their own media and incubation conditions**
- Every plate image has its own free-text `media` (e.g. "YPD agar", "WLN
  agar") and `atmosphere`/conditions (e.g. "aerobic", "anaerobic", "5% CO2")
  field, shown on its card on the species page. Both fields are plain typed
  text with a suggestions dropdown (`<datalist>`) of common values already
  in the app -- the suggestions never restrict what you can type.
- Plate metadata (media, conditions, protocol, lighting, angle, resolution,
  background, captured by/date/time) can be **changed after the fact** from
  a "Change media / conditions / capture details" panel on each plate's
  card -- for when a plate was logged in a hurry or the wrong condition was
  picked. Deleting a plate image was already possible and still is.

**Upload now accepts multiple plates in one go**
- The upload form is no longer locked to one photo per submission: an "+
  Add another plate" button adds as many plate rows as you need (each with
  its own photo, media, and conditions), with a "Remove this plate" button
  on any row once there's more than one. Shared capture metadata (protocol,
  lighting, angle, captured by/date/time, etc.) still applies to every
  plate in that batch, since it's normally the same for one capture
  session, but each plate's media/conditions are independent.

**3D model generation is now optional and separate from upload**
- Uploading a plate photo no longer automatically builds a 3D relief.
  Instead, each plate's card gets a "Build 3D model (optional)" link --
  a plain `GET` request, so it's a normal link you can click, not a form --
  that builds the model only for that plate, only when you want one. This
  was a deliberate, explicit request to decouple the (slower, CPU-heavier)
  3D step from upload itself, especially useful when logging several
  plates at once and only caring about a 3D model for one of them.
  Auto-crop, coverage/elevation/margin estimation, and colony-count entry
  are unaffected -- those still happen (or stay manual, per v1.7) regardless
  of whether a 3D model is ever built.

**Date *and* time on every log, not just date**
- Revival checks, Gram stains, and plate captures each gained an optional
  `time` field alongside their existing date field (e.g. "stained at 14:30
  on 2026-10-08", not just "on 2026-10-08").
- Every logged entry already had a system `created_at` timestamp recording
  exactly when it was entered into the app; that's now shown in the UI too
  (labeled "Logged ...") next to the date/time the event itself happened,
  so there's a clear distinction between "when this happened in the lab"
  and "when it was recorded here."

## v1.9: Dark-theme calendar date-picker on every date field

- Every date field (revival date, Gram stain date, date stored, last
  verified, captured date) now opens a small calendar dropdown that matches
  the rest of the app, instead of the browser/OS's own date popup -- which
  on most platforms ignores this app's dark theme completely and shows up
  as a stark white box. Pick a day, jump months, or use the "Today"/"Clear"
  shortcuts; typing the date by hand still works too.
- Plain, dependency-free JavaScript (`static/calendar-picker.js`), no CDN
  or network call -- fits a self-hosted, LAN-only app. The value submitted
  is still a plain `YYYY-MM-DD` string, so nothing server-side changed.
- New date fields only need `class="date-input"` to get this automatically.

## v1.8: Updated logo

- Swapped in a sharper version of the logo (nav bar, hero, and all PWA/home-screen
  icons, including the maskable icon's safe-zone crop) -- same dark-theme-friendly
  cutout as before, just cleaner at every size.

## v1.7: Automatic colony counting removed; manual colony count for viability checks

- **Automatic colony counting from plate photos has been removed as a
  user-facing feature.** The v1.6 fix made the detector correctly ignore
  handwriting and printed labels, but validating it against a real lab
  photo also showed its harder remaining limitation plainly: colonies that
  are touching or otherwise merged in the photo can still be over- or
  under-split by a few, since that's a fundamentally harder segmentation
  problem. For a validation/QC context, an uncertain automatic number isn't
  good enough, so uploading a plate photo no longer reports a colony count
  or confidence at all -- it still auto-crops to the dish, estimates
  coverage/elevation/margin morphology, and builds the real 3D relief from
  the photo, exactly as before.
- **Colony count is now a plain, manually entered number**, recorded
  alongside each revival/viability check (date, performed by, growth
  result, contamination notes) on a strain's species page -- the same
  dated-history pattern already used for revivals. The strain's current
  count is shown on its viability card, and the full history (with counts)
  is shown in the revival log table.
- `plate_vision.detect_colonies()` (the scale-space blob detector fixed in
  v1.6) is kept in the codebase and still covered by its regression test
  (including the handwritten-label photo fixture) since it's a correct,
  useful piece of CV on its own -- it's just no longer wired into the live
  upload flow or trusted as an automatic count.
- Confirmed Gram stain tracking (result + optional micrograph photo, dated
  history, badge + catalog filter) is fully in place from v1.5 -- see below.

## v1.6: Fixed: handwriting and printed labels on a plate photo could be counted as colonies

- **Fixed a real counting bug**, found by validating the pipeline against an
  actual lab photo of a plate with a handwritten strain label and a printed
  date stamp: the colony-counting step (scale-space LoG blob detection) ran
  directly on the raw grayscale photo, completely bypassing the
  artifact-suppression logic that already existed for coverage/morphology
  reporting. Loops and curves in handwriting (and printed dot-matrix
  characters) are blob-shaped at the same scale as a real colony, so they
  were confidently counted as colonies -- in the validation photo, 6 real
  colonies came back as a confidently-reported 24.
- **Fix:** candidate colony blobs are now additionally screened by shape
  (compact, well-filled regions survive; thin, sparsely-filled ones -- ink
  strokes, grid lines -- are rejected), reusing and extending the
  artifact-suppressed colony-intensity signal rather than trusting raw pixel
  intensity alone. Confidence scoring was also corrected to stop being
  dragged down by leftover artifact area that the count correctly excludes.
- This plate photo is now a permanent regression fixture
  (`test_fixtures/handwritten_label_plate.jpg`), so this class of bug can't
  silently come back.
- **Still an open limitation** (tracked in the manuscript's Limitations
  section): colonies that are touching or otherwise merged in the photo can
  still be over- or under-split by a few, since that's a harder segmentation
  problem than artifact rejection. The pipeline already flags these cases as
  low-confidence/"worth a visual double-check" rather than reporting a
  falsely-precise number -- a real ground-truth benchmarking study (proposed
  in the manuscript) is the right way to quantify this precisely.

## v1.5: Gram stain tracking (result + micrograph)

- **Gram stain** is now a proper tracked field, not just free text: record a
  result (positive / negative / variable / not done), who stained it, the
  date, magnification, and an optional micrograph photo -- from the species
  page. Every stain is kept as dated history (a strain can be re-stained
  later without losing the earlier record), and the strain's current result
  shows as a color-coded badge on its own page and as a new "Gram" column
  and filter on the catalog.
- The AI search box and "Ask AI" chat both understand Gram stain results too
  (e.g. "gram-positive spoilage strains"), and it's included in the data
  export.
- Adding a strain now asks for its Gram stain result up front (optional);
  editing a strain uses the same controlled dropdown instead of free text,
  so values stay consistent across the catalog.

## v1.4: Logo polish

- **New logo**, cleanly cut out so it blends with the app's dark theme
  instead of showing as a pale rectangular box in the nav bar and hero.
- The AI search box and "Ask AI" nav link remain visible in the UI exactly
  as before -- no change here. Both continue to work with no Anthropic
  subscription required: until `ANTHROPIC_API_KEY` is set, they flash a
  plain "AI search/chat is off" message and the rest of the app is
  unaffected either way.

## v1.3: Honest upload feedback + easier API key setup

- **Fixed:** uploading a plate photo always said "...and built a 3D relief,"
  even on a machine where colony counting couldn't actually run (e.g.
  `opencv-python-headless` or `scipy` didn't install correctly) -- the
  failure was being silently swallowed. The upload page now says plainly
  what happened: a successful colony count, a relief built with counting
  unavailable (and why), or a build failure (and why), instead of a blanket
  success claim.
- The terminal now prints a short status line on startup: whether colony
  counting / the photo-driven 3D relief, AI-assisted features, and QR-code
  phone access are each on or off, so a setup problem shows up immediately
  instead of being discovered later as a missing feature.
- **Easier `ANTHROPIC_API_KEY` setup:** copy `.env.example` to `.env`, fill in
  your key, and restart -- no need to set a shell environment variable every
  time. (Setting it as a shell variable still works too, for anyone who
  prefers that.)

## v1.2: Traffic-light revival status

- Viability status is now color-coded everywhere it's shown (dashboard,
  species page, edit page): **green** = not due, **amber** = due within the
  next 5 days (an early-warning heads-up), **red** = due today or overdue.
- The "Strains needing revival" dashboard now also surfaces amber "due soon"
  strains, not just ones that are already due or overdue, so a revival can be
  planned for ahead of time instead of noticed only once it's late.

## v1.1: AI-assisted search & navigation

- **AI search box** on the catalog page: type a plain-English request (e.g.
  "spoilage-risk strains not revived in 6 months") and it's translated into
  the catalog's existing filters. The AI only ever picks from the real
  genus/role/collection-type values already in your catalog -- anything it
  gets wrong just falls back to a plain keyword search, it never runs its
  own query against the database.
- **Ask AI chat page** (`/ai-chat`): open-ended questions about the whole
  collection ("which strains are overdue this week?", "tell me about our
  Brettanomyces strains"), answered from a live snapshot of your actual
  catalog data rather than a guess. Conversation history is kept only in
  your browser session, not saved to the database.
- Both features stay off unless `ANTHROPIC_API_KEY` is set, same as the
  other AI-assisted features -- the rest of the app is unaffected either way.

## v1.0: Microbial Digital Library (first version for the team)

**Rebrand**
- Renamed the app from "Microbial 3D Collection" to "Microbial Digital Library"
  and switched the collection-ID prefix from `MC3D-` to `MDL-`.
- New logo and a proper landing page (hero + feature tiles) separate from the
  dense browse/search catalog, which now lives at `/catalog`.

**Library vs. validation panel**
- Added `collection_type` (`library` / `validation` / `reference` / `other`)
  so the freezer strain library and the validation/QC biological-indicator
  panel can be browsed and filtered separately, while staying in one tool.
  Seeded with a Bacillus subtilis ATCC 6633 validation-panel example.

**Real photo -> 3D translation**
- Plate photos are no longer just pasted onto a generic disc: a classical
  computer-vision pipeline (OpenCV + scipy, no network calls) auto-crops to
  the dish boundary, estimates a colony-vs-background signal from color and
  local texture, and builds a genuine height-map relief of that photo's
  actual colony layout, with the photo baked on as a texture. Verified
  against real plate photos, including a dense mold plate, a printed
  counting grid, and a plate photographed through a gloved hand -- all of
  which previously confused the background estimate or got mistaken for
  colonies.
- Added a manual background-marker override for cases the automatic estimate
  still gets wrong.
- Any species without a defined 3D shape now still gets a reasonable
  stylized model, via a fallback chain, instead of silently generating
  nothing.

**Colony counting**
- Individual colonies are now counted and sized directly from the photo
  using scale-space blob detection, returned with a confidence score. On a
  confluent/overlapping plate, the app says plainly that colonies can't be
  reliably counted rather than returning a confident-looking wrong number.

**Viability / revival tracking**
- Strains can be marked `periodic`, `stable`, `longTerm`, or `unknown` for
  viability monitoring. Periodic strains get a revival interval; the landing
  page surfaces anything due or overdue, with who added the strain and the
  last revival result. Every revival check is logged (date, performed by,
  growth result, contamination notes) with full history on the species page.
- Due-date arithmetic is plain, deterministic code -- not an AI guess --
  because getting a date wrong here risks losing a culture.

**Attribution**
- Strains record who added them; plate uploads record who uploaded them and
  when; revival checks record who performed them. Also plain, deterministic
  fields rather than AI-inferred.

**Smaller fixes**
- The free-text "brewing role" field allowed near-duplicate values (e.g.
  "souring/spoilage" next to "spoilage/souring"), which showed up as
  duplicate-looking entries in filters. It's now a canonical dropdown
  everywhere it's entered or edited.

**Sharing**
- `/connect` shows a QR code + LAN link so any device on the lab's network
  can open the same live catalog with no install. The app also installs as a
  home-screen PWA (icons + manifest + a service worker that only ever caches
  static assets, never catalog data, so an installed copy never looks stale).

**Optional AI assistance**
- Draft notes, brewing-relevance scoring, and plate-metadata QC checks are
  available if `ANTHROPIC_API_KEY` is set, and silently unavailable
  otherwise. AI morphology extraction and AI-driven model generation from an
  earlier draft of this feature set were superseded by the classical CV
  pipeline above, which does both deterministically and offline.
