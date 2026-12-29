# BenchStock: a self-hosted lab web app for research groups

[![DOI](https://zenodo.org/badge/github/1450764503.svg)](https://doi.org/10.5281/zenodo.25734815)

**Project page and 53 second tour:** https://emmajoy5.github.io/BenchStock/

BenchStock is for research groups and departments: several labs can share one
installation, and inside a lab every record belongs to a project that only its
members can open. It began from the code of the Microbial Digital Library, a
separate tool for a single industrial laboratory, and the two are now developed
separately.

A browser-based tool for keeping a research group's stocks: microbial strains,
plant seed stocks, insect lines, cell lines, plasmids, primers, DNA and RNA
extracts, and biological and environmental samples. Each kind of record has its
own fields, and every record has a storage position, a project, a printable QR
label and links to the records it came from. Plasmids get a map, primers a
melting temperature, and every stored sequence can be searched. Microbial strains
keep the full set of culture tools from the Microbial Digital Library: plate
photos with their conditions, colony analysis, 3D models and Gram stain history.

It runs on your own computer or server. No SharePoint, no Power BI, and no cloud
service is needed. Everything lives in one data folder on the computer where you
run it.

It is free to use and change under the MIT licence (see "Licence" at the end).

## How people open it

The app runs on the computer where you start it. Which address you use depends
on who needs to reach it:

- **Just you, on one computer:** open `http://127.0.0.1:5000` (or
  `http://localhost:5000`). That address always means "this computer", so it
  works only for the person running the app. Each person who installs the app
  has their own separate copy.
- **A whole lab on the same network:** one computer runs the app and everyone
  else opens its network address, for example `http://192.168.1.20:5000`. The
  **Connect** page in the app shows the exact address and a QR code for phones.
- **Access from anywhere:** put the app on a server with a web address and
  HTTPS. See "Deploying for real use" below.

One install can serve more than one lab; each lab signs itself up at
`/signup` (with an activation code from the platform administrator) and gets its own walled-off catalog, invisible to every other lab
on the install (see "Accounts & access" below).

## Projects and who can see what

Every record belongs to exactly one project, for example "Soil survey" or
"Antibiotic screen". People see only the projects they have access to.

- **Creating projects.** Anyone with a lab account can create projects, give
  each a category of their own (used for filtering) and set its status
  (active, completed or archived). Each project has an 8 character access code.
- **Sharing.** A colleague enters the code on the Projects page. This only
  creates a request. The owner then approves it and chooses a role: viewer
  (read only) or editor (can add and change records). The owner can change a
  role, remove a person, create a new code (the old one stops working) or
  switch the code off.
- **Lab administrators** (the PI, lab manager or supervisor) can open every
  project in their lab and act as its owner. They hand out access to students.
  Research students see only their own projects and those shared with them.
- **Progress.** A project carries the stage it has reached, a rough percentage
  and a line saying what happened. The home page lists the active projects
  that way and lets whoever is doing the work update them from there. Every
  update is kept, so a project reads as a diary of what was done and when.
- **Supervision.** A project can also hold a plan, assignments and comments.
  The person doing the study writes the plan: the aim, the question, the
  approach, what should come out of it and the dates. The supervisor (the
  project's owner, or any lab administrator) sets assignments with a due date
  and whose they are; the student can add their own, and moves theirs along
  (to do, in progress, blocked, done) while the supervisor can move any of
  them. Any of yours that are not done appear on your home page with the late
  ones marked. Comments go on the project or on one assignment, with who and
  when, and viewers can write them too, so a student reading somebody else's
  project can still ask. You can delete your own comment; the supervisor can
  delete any. An archived project takes no new plan, work or comments.
- **Moving records.** Only a project's owner or the lab administrator can move
  a record to another project. Editors cannot take a record out of a project.
- **Filtering.** The Catalog can be filtered by project, by project category and
  by each record's data category.
- **Data category and source.** Every record has its own data category: public,
  internal (the default), confidential or restricted (personal, clinical or under
  a legal agreement such as an MTA). It also has a source: another laboratory, a
  culture collection or supplier, isolated or made in this lab, field or
  environmental sampling, clinical, an online database, or other, with a line of
  details. Both are set on the record's form, shown on its page, and included in
  imports and exports. The category is a label for people handling the data;
  who can open the record is still decided by its project.
- **Wrong codes.** After 5 wrong project codes in 15 minutes an account has to
  wait before trying again. The lockout is stored in the database and recorded
  in the lab's access history.
- **Access history.** Every request, approval, refusal, removal, role change, new
  or switched-off code, hand-over and lockout is recorded with who did it, to
  whom and when. A project's owner sees its history on the project page.
- **Who can see what.** Lab administrators have a report (Admin > Who can see
  what) listing every project, its owner and members and the lab's access
  history. It downloads as a spreadsheet.
- **People leaving.** An owner or a lab administrator can hand a project to
  another person in the lab; the previous owner stays on as an editor if their
  account is still active. Deactivating someone who owns projects takes the
  administrator to the access report so the projects can be handed on.
  Archiving a project switches its access code off and turns away anyone still
  waiting; it cannot be given a new code until it is set back to active.
- **Storage map.** It shows every position in use. A position used by a project
  you cannot open is shown as occupied, with no details about the record.
- **Upgrading from 4.6.0.** On first start each lab gets a project called
  "General" that holds all existing records. The lab administrator owns it and
  existing users are added as editors, so nothing disappears.
- **Limits.** Project access controls what the app shows. It does not stop the
  person who runs the server from opening the database file. There has been no
  independent security audit.

## Record types

"Add record" first asks what you are adding. The built-in types are:

| Group | Type | ID | Own fields include | Regular check |
|---|---|---|---|---|
| Organisms and cell lines | Microbial strain | BS-SACCER-001 | group, biosafety level, genetic modification, genotype; plus Gram stain, lab images, 3D models | revival |
| | Plant line | BS-ARATHA-001 | genotype, generation, seed lot, harvest date, germination rate, selection marker, stock centre ID | germination test, yearly |
| | Insect stock | BS-DROMEL-001 | genotype, stock centre ID, rearing temperature, food, stage kept | transfer to fresh food, every 14 days |
| | Cell line | BS-CEL-0001 | species, tissue, medium, passage number, mycoplasma status and date, authentication | mycoplasma test, every 90 days |
| Molecular biology | Plasmid | BS-PLS-0001 | backbone, insert, use, selection, host, promoter, tags, sequence, Addgene ID | |
| | Oligo or primer | BS-OLI-0001 | sequence, purpose, target, direction, partner, modifications, purification, stock concentration | |
| | DNA or RNA extract | BS-EXT-0001 | kind, concentration, A260/280, A260/230, volume, method, date | |
| Biological and environmental samples | Biological sample | BS-BIO-0001 | sample type, organism, tissue, stage, collection date and site, preservation, permit reference | |
| | Environmental sample | BS-ENV-0001 | the MIxS fields NCBI asks for with a BioSample | |

Strains, plant lines and insect stocks are named by genus and species, and their
IDs come from the name as before. Everything else has a name and an ID from the
type's code. `ID_PREFIX` sets the first part (`BS` unless you change it; set
`ID_PREFIX=MDL` to keep the IDs of an upgraded Microbial Digital Library).

The regular checks work like strain revivals: give a record an interval and it
shows on the home page when it is due, green, amber or red. Log the check from
the record's page.

**Your own types.** A lab administrator can add types under Admin > Record types,
for example antibodies, enzymes or tissue blocks. Write one field per line:

```
Host species | choice | required | Mouse; Rabbit; Goat
Clone
Dilution for western blot
Received on | date
```

The kinds are short text, long text, number, whole number, date, choice and DNA
sequence. Built-in types the lab does not use can be hidden there too, so the Add
record page stays short; records of a hidden type still open.

**Links.** Any record can be linked to another: isolated from, extracted from,
derived from, made with, contains, or related to. Both records show the link.
The add form takes a link too, and a sample's page has "add an isolate" and
"add an extract" shortcuts that fill it in. A record that others link to can't be
deleted until those links are removed, so no history is lost by accident.

**Sequences.** Plasmids and oligos have a sequence field (custom types can have
one too). Paste the sequence, or upload a GenBank or FASTA file on the record
page; GenBank files from SnapGene, Benchling, ApE or NCBI bring their features.
A plasmid's page draws a circular map with its features and the common enzymes
that cut once. An oligo's page gives its length, GC content, reverse complement
and melting temperature (nearest neighbour, SantaLucia 1998 parameters, 50 mM
Na+, 250 nM oligo). Sequence search (in the menu) looks through every stored
sequence you can open, on both strands, with up to three mismatches, and marks
matches whose last five bases at the 3' end don't pair. These are calculations
from the sequence as typed; check anything that matters with your usual tools.

## Sequence data and environmental samples

**Sequencing records** (menu: Sequencing data) describe genomes, amplicons,
metagenomes and transcriptomes. Each one belongs to a project, points to the
record that was sequenced (a strain, an extract, an environmental sample or any
other record), and can name an extract that isn't a record. It holds the public
accessions, checked for format and linked to NCBI:

| Field | Format | Example |
|---|---|---|
| BioProject | PRJNA, PRJEB or PRJDB and digits | PRJNA123456 |
| BioSample | SAMN, SAMEA or SAMD and digits | SAMN12345678 |
| SRA runs (several) | SRR, ERR or DRR and digits | SRR1234567 |
| GenBank (several) | GenBank, WGS or RefSeq nucleotide | CP012345.1, NZ_CP012345.1 |
| Assembly | GCA_ or GCF_ and 9 digits, version | GCA_000005845.2 |

The format check catches typing mistakes; it does not look the accession up.
**Data files are never uploaded or stored.** A record lists where each file is
(a path on a server or share) with its SHA-256 or MD5 checksum and size.
`python verify_sequence_files.py check --root /path/to/data` checks every listed
file against its checksum, and `python verify_sequence_files.py hash FILE`
prints the checksum to copy in. Nothing is ever submitted to NCBI.

**Environmental samples** are a record type. They carry the MIxS fields that
NCBI BioSample asks for: collection date, geographic location (Country:region,
locality, checked against the INSDC country list), latitude and longitude, the
three ENVO environment terms, and the fields of the chosen MIxS package (depth and
elevation for soil, the host for host-associated samples, and so on). Each
sample's page says which MIxS fields are still missing. Sample names are unique
in a lab, as a BioSample sheet needs. The "MIxS sheet" link gives a CSV with the
MIxS column names and lat_lon in NCBI's form, to help fill in a BioSample
submission. Samples made with BenchStock 5.0.0 are moved into records the first
time the new version starts: each keeps its ENV-00001 style ID, its isolates are
linked to it, and its old address still opens it.

## Quick start

```bash
# 1) install dependencies (once)
pip install -r requirements.txt
#    (or requirements-tested.txt for the exact versions the tests last passed with)

# 2) run
python app.py

# 3) open in your browser
#    on this machine:  http://localhost:5000
#    other lab machines on the same network:  http://<this-machine-ip>:5000
#    or scan the QR code at /connect from any phone on the same network
```

The app binds `0.0.0.0:5000`, so any lab machine on the same Wi-Fi/LAN can
reach it, and the catalog stays in sync for everyone; there's nothing to
install, and nothing per-device to fall out of date. The app does require
logging in (see "Accounts & access" below). It's built so one install can
host more than one lab, each with its own walled-off catalog, on first
run, it creates the one platform superadmin account (for managing labs, not
for day-to-day cataloging) and prints its username and password **once**, to
the same terminal you ran `python app.py` in:

```
============================================================
First run: created the platform superadmin account.
  Username: superadmin
  Password: a1B2-xxxxxxxx
  (Set ADMIN_USERNAME / ADMIN_PASSWORD in .env to choose your own instead.)
  A new lab needs an activation code from you: log in, open Platform admin, create one.
============================================================
```

Copy that password down before it scrolls away; it's not shown again. If
you'd rather pick your own username/password up front instead of a
generated one, set `ADMIN_USERNAME` and `ADMIN_PASSWORD` in `.env` (see
`.env.example`) before the first run. **Next step:** log in as that
superadmin (you land on *Platform admin*), click *Create activation code*, and
give the code to the person setting up the lab. They enter it at `/signup`
together with their lab name and login, and become that lab's admin. A code
works once and expires after 14 days; without one, nobody can create a lab
(see "Accounts & access" below). Lost the superadmin password? Run
`python reset_superadmin.py` on the machine that hosts the app.

## Keeping the record trustworthy

Version 5.3 adds the safeguards a lab needs before it relies on the catalogue.

- **Change history.** Every change to a record is kept: who made it, when, and each
  field's value before and after. Checks, Gram stains, plate photos, links,
  sequences, storage moves, imports, deletions and restores are all in it. A
  record's page shows its recent changes, with a link to the full history and a CSV
  download; lab administrators see every change in the lab under Admin > Change
  history, filtered by record, person, kind of change and date. History rows
  cannot be edited or removed from inside the app (database triggers refuse it).
- **Recycle bin instead of permanent delete.** Deleting a record asks for a reason.
  The record goes to the recycle bin with its photos, models, checks, Gram stains,
  links and accessions, and can be restored for 30 days (`RECYCLE_BIN_DAYS`) by the
  project's owner, the person who deleted it, or a lab administrator. After that it
  is removed for good. A deleted record's ID is never given to another record.
- **Edit conflicts.** If someone else saves a record while you have its edit page
  open, your save is stopped. The page shows what they changed and keeps what you
  typed, so you can check and save again.
- **Checks that cannot quietly go wrong.** A failed check stays red until a passing
  one is logged, and never moves the due date on. The due date counts from the last
  passing check, or from the date of a check made before the record was entered
  (on the form or by import), or from the date stored. A schedule with no date to
  count from is red, not "not due". Checks dated in the future are refused. A wrong
  entry is voided with a reason, never deleted, and stops counting.
- **Reminder emails.** Once a week each person gets a list of the checks due in the
  records they can change, and the project's owners and the lab's administrators are
  emailed as soon as a check fails. Admin > Reminder emails sets the day, shows each
  person's list and the outbox, and sends a test. People can turn the emails off
  under My account. Needs the mail settings and `python send_reminders.py` daily
  from cron (see "Deploying for real use").
- **Backup status.** `backup.py --verify` restores each new archive into a temporary
  folder to prove it can be read. The Admin and Platform admin pages show when the
  last backup was made and checked, and warn when it is more than two days old.
  `/health` reports the same to the IT team's monitoring.
- **Defined storage.** A lab administrator lists the freezers and boxes once
  (Admin > Storage set-up), with each box's size. The forms then offer those boxes
  instead of free text, and a position must exist in the box (A1 to I9 in a 9 x 9
  box). The set-up page groups locations already typed in different ways ("-80A",
  "-80 a") so they can be merged in one step, with each change in the records'
  history. Renaming a box changes it on every record stored there. The storage map
  shows each box's size, empty boxes, and positions that cannot exist.

## NCBI lookups

Version 5.5 connects sequencing records to NCBI.

- **Fill in.** On a new or edited sequencing record, type an assembly or GenBank
  accession and press Fill in: the BioSample, BioProject and the genome's details
  come from NCBI. Only empty fields are filled, and you check them before saving.
- **Look up at NCBI.** Checks that each accession on the record exists and that they
  agree with each other and with the record. The result, with the date, stays on the
  record and in its history.
- **Plasmids from GenBank.** Fetch a plasmid's sequence and features by accession.

The server needs to reach `eutils.ncbi.nlm.nih.gov` and `api.ncbi.nlm.nih.gov`
over HTTPS. Set `NCBI_LOOKUPS=0` where it can't, and run `python ncbi.py` to check
the connection.

## Stock, aliquots and scanning

Version 5.4 helps a group know what is in the freezer and who has it.

- **Stock.** A record can carry an amount and a level below which it counts as
  low. Buttons on the record page take one off, add, or set a new count, and the
  Stock page lists everything low or taken out.
- **Out of the freezer.** "Take out" records who has the tube, why and when it
  should be back. Putting it back can give a new position. The storage map, the
  home page and the weekly email show what is out.
- **Aliquots.** Split a record into numbered aliquots, each with its own position
  and label. Each one is taken out, returned, used up or thrown away on its own.
- **Scan.** Point the phone at a label to open the record, or to take the tube out
  or put it back. Phones whose browser can't read QR codes take a photo instead.
  A box check walks through one box and lists what is missing or misplaced.
- **Files.** Attach protocols, certificates, gels and agreements to a record. Only
  people who can see the record can open them.
- **Freezer breakdown.** One page (or CSV) lists every tube in a freezer, box by
  box, so it can be emptied in a hurry. A whole box can be moved to another freezer
  in one step.
- **Bulk edit.** Tick records in the catalogue and move them, tag them, or set their
  category or check schedule together, after a preview.

## What it does

- **Landing page**: counts by group, every check that is due (revivals,
  germination tests, transfers, mycoplasma tests), and shortcuts.
- **Catalog**: search every record by name, ID, notes or any type field, and
  filter by type or group of types, project and data category. Strain filters
  (genus, Gram stain, collection type) are under "More filters".
- **Record pages**: the type's fields, storage, links, sequence tools for
  plasmids and oligos, checks, accessions and sequencing records. Strain pages
  also have lab images, Gram stains and 3D models.
- **Bulk import** (admin): bring in an existing list from Excel or CSV, with
  automatic column matching, a preview, and duplicate detection. A "Record type"
  column lets one file hold strains, plasmids and primers together, and each
  type's fields are matched by name.
- **Custom fields** (admin): fields on every record, whatever its type. For
  fields that belong to one kind of record, add a record type instead.
- **Storage map and labels**: record freezer / rack / box / position, see
  where everything is kept, and print QR-code labels for tubes and boxes.
  A new isolate must have a freezer or fridge and a box. Saving a position that
  another isolate already holds shows a warning, and the Storage page lists
  isolates that have no location at the top.
- **Upload plate images**: add one plate or several at once (an "+ Add
  another plate" button adds rows, each removable), every plate with its
  own photo, **media** (e.g. "YPD agar"), and **conditions**
  (aerobic/anaerobic/etc, free text with suggestions). Shared capture
  metadata (lighting, angle, scale-bar, protocol version, who uploaded it,
  captured date **and time**) applies to the whole batch. Each upload
  automatically:
  - auto-crops to the dish boundary (so background, hands, or gloves never
    get mistaken for growth),
  - estimates coverage / elevation / margin morphology.

  Building the 3D relief is a separate, optional step, a plain "Build 3D
  model" link on each plate's card, so a batch upload doesn't pay the
  (slower) 3D cost for plates you don't need a model for. A plate's media,
  conditions, and other capture details can also be changed after the fact,
  or the image deleted, from its card on the species page.

  Colony counting used to also be automatic (scale-space blob detection on
  the photo), but it could misread handwriting or a printed label on the
  plate as colonies, and can't reliably split colonies that are touching.
  It's been removed as a user-facing feature; colony counts are now a
  plain number entered by hand (see below).
- **Viability / revival tracking**: mark a strain `periodic`, `stable`,
  `longTerm`, or `unknown`; periodic strains get a revival interval, and the
  dashboard surfaces anything due or overdue before a culture is lost, not
  after. Every revival check is logged with who did it, the result, an
  optional manual colony count (e.g. a CFU count on the viability plate),
  and the date **and time** of the check, kept as dated history alongside
  the rest of the revival log; each entry also shows exactly when it was
  recorded (separate from when the check itself happened).
- **Gram stain tracking**: record a strain's Gram stain result (positive /
  negative / variable / not done), with an optional micrograph photo, who
  did the stain, the date and time, and magnification. The image field is
  available both from the dedicated "Log a Gram stain" form on the species
  page **and** right on the add and edit forms of a strain, next to the
  dropdown. Kept as dated history so a strain can be re-stained later, with
  the current result shown as a color-coded badge on the species page and
  the catalog (which can also be filtered by it).
- **Sample source**: record where a sample came from: **Lab** (picked from
  an admin-curated dropdown of lab names) or **Online reference database**
  (a free-text reference). Shown on the species page and editable from
  "Edit strain" like any other field.
- **Add record**: picks the type first, then assigns the next ID
  (`BS-SACCER-001` for organisms, `BS-PLS-0001` for other types).
- **Generate models**: stylized procedural cell + colony models for any
  species, even ones with no custom shape defined (a fallback chain always
  produces something reasonable).
- **Connect on your phone**: QR code + LAN link, and the app installs as a
  home-screen PWA with no app-store step (you'll still need to log in once
  you open it, see "Accounts & access" below).
- **Export**: a one-click ZIP of the whole catalog (per-table CSVs, a flat
  CSV, and one CSV per record type with its fields as columns) or a single
  Excel workbook, any time. Your data
  is never locked into this tool. Admin-only (see below); account
  passwords are never included in either export.
- **Feedback and evaluation**: two quick required questions (`/feedback`), plus
  an optional questionnaire for lab users, built so the answers can support a
  paper. It covers who answered (role, lab type, collection size), how cultures
  were tracked before, minutes to find or record a strain before and after, hours
  saved per week, mix-ups and overdue cultures the app caught, errors seen, how
  useful each feature was, the ten item System Usability Scale (scored 0 to 100),
  a likelihood to recommend score, and open comments. When a response is sent the
  app also measures the lab's real usage (strains, strains with a location, plate
  photos, revival checks, days in use, app version). A box asks permission to use
  the anonymous answers in research. Responses stay in the lab's own database.
  `/feedback/summary` shows the figures, and a lab admin can download a ZIP with
  `responses.csv` (anonymous, only consenting responses) and
  `data_dictionary.csv` for statistics or a supplement. Names and email addresses
  are never in that download. The System Usability Scale is by John Brooke (1996);
  cite it if you report scores.
- **Optional AI assistance, off by default**: draft notes, flag incomplete
  capture metadata, answer plain-English catalogue searches, and answer
  open-ended questions about the collection (the "Ask AI" chat page). These
  are the only parts that use a service outside the lab: they send the
  question and the catalogue text needed to answer it to Anthropic. They work
  only if the lab buys an API key of its own and sets `ANTHROPIC_API_KEY`,
  and the lab pays Anthropic for what it uses. With no key the pages are not
  shown at all, nothing is sent anywhere, and every other part of the app
  works as it is.
  Colony counts, calculating revival due-dates, and recording who-did-what
  are **not** AI (or CV-auto-detected) features: they're plain,
  deterministic code and plain manual entry, so they behave the same way
  every time.

## Accounts & access

The app requires logging in (`/login`); there's no anonymous access, even
on your own LAN. One install can host more than one lab, and each lab's data
is walled off from every other lab's: nobody in Lab B can see or touch
anything that belongs to Lab A, including through the data export, AI
search/chat, or by guessing a URL. A lab sets itself up at `/signup` with an activation code from the platform administrator --
name the lab, pick a username and password, and it's ready to use
immediately after that. People who join an *existing* lab need its admin's approval.

Three roles:

- **user**: the regular account for day-to-day work. A user creates their own
  projects and works fully in them (records, revival checks, Gram stains, plate
  photos), and sees other people's projects only when given access, as viewer
  or editor (see "Projects and who can see what" above).
- **admin**: the PI or lab manager. Can open every project in the lab, plus the
  handful of things that affect everyone in that lab or the lab's own setup
  rather than one record:
  - downloading that lab's full data export (`Export data`, both the ZIP and
    the Excel profile),
  - managing that lab's accounts and its source-labs dropdown, from the
    **Admin** page (`/admin`): add/deactivate/reactivate a user, reset a
    password, make a password reset link, add/remove source labs, and rename the lab's own account.
  Signing up at `/signup` automatically makes you the first admin of your
  new lab; from there, that admin adds accounts for the rest of the team
  from the Admin page.
- **superadmin**: the one platform-level account (see Quick start above),
  not scoped to any lab. It can see every lab's name and basic counts on
  `/superadmin`, and suspend or reactivate a lab (e.g. for an abuse or
  billing issue), but it never sees a lab's actual catalog data; it's kept
  out of every ordinary route a lab's own users and admins use. There's only
  one way to get this role: the automatic bootstrap on first run.

**Creating a lab needs an activation code.** Only the platform superadmin can
issue them (Platform admin > Create activation code; each works once and
expires after 14 days). This stops a stranger who can reach the install from
setting up a lab. For a private one-person install you can switch the
requirement off with `REQUIRE_ACTIVATION_CODE=0` in `.env`.

**Adding people to an existing lab.** Signing up with a lab name always creates
a *new, separate* lab. To give a colleague an account in *your* lab, give them
the lab's **join code**: it is on the
Admin page (e.g. `K7QM-4TXD`). They open `/signup`, enter it in "Joining a lab
that already exists?", and choose their own login, which stays inactive until
one of the lab's admins approves it (Admin > Join requests, with a count badge
in the menu). Anyone who learns the code still can't see any data without that approval.
Alternatively an admin can create their account under Users on the Admin page.
A second lab can't be created with the same name as an existing one. If a join
code leaks, "Make a new code" on the Admin page invalidates the old one
(people who already joined are unaffected). Several people can be signed in to
one lab at the same time, on different devices, and changes show up as soon as
the page is reloaded. An account on its own shows no records: people see the
projects they own or have been given access to.

**About and Contact.** `/about` describes the tool and `/contact` has a message
form; both open without signing in and are linked from the menu and footer.
Messages (including requests for an activation code or join code) appear in the
platform administrator's **Messages** section on the Platform admin page. To
show your own details on the Contact page, set `CONTACT_NAME`, `CONTACT_ORG`,
`CONTACT_EMAIL`, `CONTACT_PHONE`, `CONTACT_WEBSITE` and `CONTACT_NOTE` in `.env`
(see `.env.example`); only what you set is displayed.

Passwords are never stored in plain text, and the `users` table (and its
password hashes) is never included in any data export, admin or not.
Passwords must be at least 8 characters, not the same as the username, and
not a well-known one (`password1` and the like). Anyone can change their own
from **My account** (click your username in the top bar). Changing or resetting
a password ends every other sign-in to that account.
Usernames are shared across the whole install (login is by username alone,
with no separate "which lab" step), so `/signup` reports a plain, specific
error if the one you want is already taken by another lab's account.

### Forgotten passwords

The log-in page has a **Forgot your password?** link (`/forgot`). The person
enters their username, or the email address saved on their account, and one of
two things happens:

- **With email.** If the account has an email address (people add one under
  My account) and the server can send mail (`SMTP_HOST`, `SMTP_FROM` and
  `PUBLIC_BASE_URL` set, see `.env.example`), a reset link is emailed. It works
  once, for 60 minutes. At most three are sent to one account in an hour.
- **Without email.** The lab's administrators see the request under
  **Admin > Password help**, with a count in the menu. An administrator checks
  it is really that person, clicks **Make reset link** and passes the link on
  in person or by a message only they read. It works once, for 24 hours. The
  administrator never sees the new password.

The page gives the same answer whether or not the account exists, so it cannot
be used to find out who has an account. An administrator can also make a link
at any time from the Users table, or type a new password with **Set password**
when the person is with them. Making a new link cancels older ones. Using a link
changes the password, clears any lockout and ends every other sign-in; two-step
sign-in stays on. Every link made, used, cancelled or expired, and every password
set by an administrator, is listed under **Recent password resets** on the Admin
page.

**A lab's only administrator is locked out.** Their request also appears on the
platform administrator's page (**Password help from lab administrators**). The
platform administrator checks who is asking, for example by phone, and makes the
link; the lab sees on its Admin page that they did. The platform administrator
only sees names, never the lab's records. Whoever runs the server can also make a
link directly:

```bash
python reset_password.py USERNAME
```

**The platform administrator** resets their own password on the server with
`python reset_superadmin.py`.

If *nothing* can log in any more, restore the latest backup (see "Backup and
restore" under "Deploying for real use"). Deleting `microbe_catalog.db` starts a
fresh installation and loses every lab's records, so keep that as a true last
resort.

## Turning on the optional AI features

By default `ANTHROPIC_API_KEY` isn't set, so the AI drafting, QC, search and
chat features are off and their pages and buttons are not shown. Nothing
leaves the lab in that state, and everything else in the app works fully.

Think about this before turning them on. These features send the question and
the catalogue text needed to answer it to Anthropic, a company outside your
lab, so they are not suitable for records your lab may not share. The key is
yours to buy and yours to pay for: BenchStock has no key of its own, and the
authors see nothing and pay nothing. If the lab decides it wants them, get a
key from https://console.anthropic.com/ (Settings -> API Keys), then set it
one of two ways:

**Easiest, a `.env` file (recommended):**
1. Copy `.env.example` to a new file named `.env`, in this same folder.
2. Open it and replace the placeholder with your real key.
3. Restart the app (`python app.py`). That's it; it's picked up automatically.

**Alternative, a shell/environment variable** (if you'd rather not keep the
key in a file): set it right before starting the app, in the same terminal:
- macOS/Linux: `export ANTHROPIC_API_KEY=sk-ant-your-key-here`
- Windows (PowerShell): `$env:ANTHROPIC_API_KEY="sk-ant-your-key-here"`
- Windows (Command Prompt): `set ANTHROPIC_API_KEY=sk-ant-your-key-here`

Then run `python app.py` in that same window. This only lasts for that one
terminal session; the `.env` file is less to repeat every time.

Either way, the terminal prints a short status line on startup saying
whether AI features, colony counting, and QR code access are each on or off,
so you can confirm it took effect without having to click through the app.

## Deploying for real use

`python app.py` starts Flask's built-in development server. That's fine for
trying the app out on a lab network, but it isn't meant for real traffic or
for exposing outside your own network. For anything beyond that:

**1. Use a production server.** `wsgi.py` is the entry point:

```bash
pip install gunicorn
gunicorn --workers 1 --threads 8 --bind 127.0.0.1:8000 wsgi:app
```

Keep it to **one worker process** (threads are fine). The login rate limiter
keeps its per-IP counters in memory, so extra worker processes would each count
separately. Per-account lockout is stored in the database and is unaffected.

**2. Put HTTPS in front of it.** Run a reverse proxy (Caddy, nginx) that
terminates TLS and forwards to gunicorn. Caddy is the shortest route:

```
benchstock.yourinstitution.example {
    reverse_proxy 127.0.0.1:8000
}
```

Once traffic is HTTPS, set these two environment variables (in `.env`):

```
FORCE_HTTPS_COOKIES=1      # session cookie is only ever sent over HTTPS
TRUST_PROXY_HEADERS=1      # use the proxy's X-Forwarded-For for rate limiting
```

Only set `TRUST_PROXY_HEADERS` when a proxy really is in front: otherwise a
client could fake that header and dodge the per-IP login limit. Leave
`FORCE_HTTPS_COOKIES` off for plain `http://` use, or logins won't stick.

**3. Or use Docker.** The included `Dockerfile` runs gunicorn and keeps
everything the app writes (database, photos, models, session key) under one
`/data` volume:

```bash
docker build -t benchstock .
docker run -d -p 8000:8000 -v benchstock-data:/data \
  -e ADMIN_USERNAME=platform-admin -e ADMIN_PASSWORD=choose-a-real-password \
  benchstock
```

(The Dockerfile has not been built or run by its author, no Docker daemon
was available, so if the build trips on something, that's a bug to report,
not something you did wrong.)

If you print labels, also pass `-e PUBLIC_BASE_URL=https://your-address` so
the QR codes open from phones (see `.env.example`).

Set `APP_DATA_DIR` yourself to get the same single-folder layout without Docker.

**4. Back it up.** `backup.py` writes one `.tar.gz` holding the database (copied
with SQLite's online-backup API, so it's consistent even while the app is
running), all photos, models (including the recycle bin), and the session key:

```bash
python backup.py --keep 14 --verify         # keep the 14 newest; check the new one by a trial restore
0 2 * * *  cd /path/to/app && python backup.py --keep 14 --verify     # nightly, in cron
```

Each run is written to `backup_status.json` in the data folder. The Admin and
Platform admin pages show it, and warn when the newest backup is older than
`BACKUP_WARN_HOURS` (48) or has not been checked by a trial restore in a month.
`/health` gives the same in JSON for monitoring, without signing in and without
any lab's data.

**Daily housekeeping.** Run `send_reminders.py` once a day. It sends each lab's
weekly list of checks on the lab's chosen day, retries mail that could not be sent,
and empties the recycle bin of records older than `RECYCLE_BIN_DAYS`:

```bash
10 7 * * *  cd /path/to/app && python send_reminders.py
python send_reminders.py --dry-run          # print today's lists, send nothing
```

Archives contain **every lab's data**, so store them as carefully as the
database. Copy archives off the machine too; a backup on the same disk doesn't
survive that disk failing. To restore, stop the app and run:

```bash
python restore.py backups/benchstock-backup-20261106-020000.tar.gz --force
```

It checks the archive first (only the database, photos, models and session key,
no links or paths outside the folder, and a database that passes SQLite's
integrity check), and moves the data it replaces into a `pre-restore-<date>`
folder instead of deleting it. `--into /another/folder` restores somewhere else,
which is a good way to check a backup now and then. `test_backup_restore.py`
runs a full backup and restore, including two-step sign-in on the restored copy.

**Built-in protections** (nothing to configure): every form carries a CSRF
token checked on every POST; an account locks for 15 minutes after 6 wrong
passwords or sign-in codes in a row (an admin resetting the password unlocks it
immediately); and each IP address is limited to 20 login and 20 sign-up attempts
per 5 minutes. Session cookies are `HttpOnly` and `SameSite=Lax`. Every page
carries a Content-Security-Policy: scripts run only from the app's own files or
from inline blocks marked with that page's one-time nonce, so a script slipped
into a record cannot run.

**5. Two-step sign-in.** Anyone can turn it on from **My account** with an
authenticator app (Microsoft Authenticator, Google Authenticator, FreeOTP, or a
password manager that shows codes). After the password the app asks for the
6-digit code; ten one-time recovery codes cover a lost phone. A lab
administrator can switch it off for someone in their lab (Admin > Users), and
`reset_superadmin.py` switches it off for the platform administrator. To make
it compulsory, set `REQUIRE_TWO_FACTOR=admins` (administrators) or
`REQUIRE_TWO_FACTOR=everyone`. The authenticator secrets are stored encrypted
with a key derived from `.secret_key`, which is in every backup; if that file is
lost, everyone has to set two-step sign-in up again.

**6. Institution sign-in (single sign-on).** BenchStock speaks OpenID Connect,
which Microsoft Entra ID, Google Workspace, Okta and Keycloak support, and
Shibboleth or SimpleSAMLphp can provide through a bridge. Ask your IT team to
register an application with the redirect address
`https://your-address/sso/callback`, then set:

```
OIDC_ISSUER=https://login.microsoftonline.com/<tenant-id>/v2.0
OIDC_CLIENT_ID=...
OIDC_CLIENT_SECRET=...
OIDC_BUTTON_LABEL=Sign in with Example University     # optional
```

A "Sign in with your institution" button then appears. Each person links their
institution account once from **My account** (after signing in with their
password), and can use either way from then on. The institution's own sign-in,
including its multi-factor rules, replaces the authenticator code for that
sign-in. Accounts are still created and approved inside BenchStock, and the
platform administrator always signs in with a password, so there is a way in if
the institution's service is down.

## A public demo

`BS_DEMO=1` turns an installation into a public demo. It holds one lab with
example records of several kinds, tubes in named positions in two boxes and one
record split into aliquots; the sign-in page shows a shared account; and
everything is wiped and rebuilt every few hours (`BS_DEMO_RESET_HOURS`, default
6). Sign-up is off, as is anything to do with accounts, users, join codes, the
lab's name, two-factor or the platform administrator. Uploads are capped at
8 MB and every page carries a banner saying the data is public and temporary.

Importing a spreadsheet, exporting, the recycle bin and the storage setup are
left working on purpose: they are the parts worth trying, and a reset undoes
them anyway.

The point of it is that somebody can try the thing in a minute without
installing anything, which is a much easier yes than asking a busy lab to set
up a server first.

**Never turn it on for an installation that holds real work.** The reset
deletes the database and everything stored with it.

## Upgrading from an earlier version

Back up first (`python backup.py`). Then unpack the new version, bring across
your data (`microbe_catalog.db`, `uploads/`, `models/` and `.secret_key`,
or point `APP_DATA_DIR` at the folder that already holds them) and start
it. The database upgrades itself; nothing to run. This has been tested
starting from real v2.0, v2.1, v3.0 and v4.0 databases.

- From **BenchStock 5.1 or earlier**: accounts gain an optional email address and
  the tables for password resets. People who are signed in stay signed in until
  their password next changes.

- From **Microbial Digital Library 4.6 or earlier**: each lab gets a project
  called "General" holding all its existing records. The lab administrator owns
  it and existing users are added as editors, so nothing disappears. Every
  record starts with the data category "internal".

- From **v3.x or earlier** (one lab, before multi-lab accounts): your strains
  and accounts move into a lab called "Default Lab" (rename it from the Admin
  page). A platform `superadmin` account is created as on a new install.
- From **v2.x** (before there were any accounts): the same, and because there
  was no login before, a `labadmin` account is also created for that lab. Its
  password is printed once in the start-up output; copy it down, sign in,
  then change it from **My account**.

## Troubleshooting: colony counting / 3D relief not showing up

Colony counting and the photo-driven 3D relief depend on `opencv-python-headless`,
`scipy`, and `Pillow` actually being installed; if `pip install -r requirements.txt`
didn't fully succeed on your machine, those features quietly don't run rather
than crashing the upload. Since v1.3, the upload page now tells you plainly
when this happens (instead of just not showing a colony count with no
explanation), and the startup message in the terminal says so too. If you see
that message, re-run `pip install -r requirements.txt` and check for errors,
then restart the app.

A 3D model is never built automatically: upload a plate photo, then use
the "Build 3D model (optional)" link on that plate's card (species page)
whenever you actually want one. Colony counts are a manual entry on a
revival/viability check, not tied to upload at all (see above).

## Files

| Path | Purpose |
|------|---------|
| `app.py` | The Flask web app (run this). |
| `microbe3d.py` | Mesh library: stylized shapes + photo-driven relief + STL/GLB exporters. |
| `scene3d.py` | The 3D viewer scene: glass Petri dish, agar and colonies built from many glossy beads, domes or branching arms (GLB only; the STL stays the printable relief). |
| `plate_vision.py` | Classical computer-vision analysis of plate photos (no network calls). |
| `shape_config.py` | Fallback chain for picking a 3D shape for any species. |
| `microbe_catalog.db` | SQLite catalog (auto-created/seeded if missing), also holds accounts and the labs list. |
| `.secret_key` | Auto-created session-signing key (keeps you logged in across restarts). Treat like a password; never share or commit it. |
| `templates/`, `static/` | HTML pages, CSS, logo, PWA manifest + service worker. |
| `uploads/` | Your uploaded plate images (saved here). |
| `models/` | Generated STL/GLB models + baked photo textures. |
| `schema.sql`, `seed_data.py`, `build_catalog.py`, `export_catalog.py`, `generate_models.py` | Reproducibility / CLI tools. |
| `wsgi.py`, `Dockerfile`, `.dockerignore` | Production deployment (gunicorn / Docker), see "Deploying for real use". |
| `backup.py`, `restore.py` | Backup of the database, photos, models and session key, and a checked restore. |
| `records.py` | Record types and their fields, custom types, values, links and IDs. |
| `seqtools.py` | GenBank and FASTA reading, plasmid maps, restriction sites, oligo Tm and sequence search (plain Python). |
| `genomics.py` | Sequencing records, and the MIxS checks and sample sheet for environmental samples. |
| `signin.py` | Two-step sign-in and institution sign-in (OpenID Connect). |
| `password_reset.py`, `reset_password.py` | Forgotten passwords: reset requests, single-use links, optional email; a link made on the server. |
| `verify_sequence_files.py` | Checks sequence data files against their recorded checksums. |
| `importer.py` | Parsing, column matching and validation for bulk CSV/Excel import (no web code). |
| `audit.py` | Change history of every record, and the edit-conflict check. |
| `recycle.py` | Recycle bin: deleting with a reason, restoring, removing for good after 30 days. |
| `storage.py` | Defined freezers and boxes, position checks, tidying typed locations. |
| `reminders.py`, `send_reminders.py` | Reminder emails (weekly list, failed checks) with an outbox; the daily job for cron. |
| `ops.py` | Backup status for the Admin pages, and `/health`. |
| `stock.py` | Stock levels, taking tubes out and putting them back, aliquots. |
| `attachments.py` | Files attached to records. |
| `scan.py`, `static/scan.js` | Scanning labels, and box checks. |
| `bulk.py` | Bulk edit from the catalogue. |
| `ncbi.py` | NCBI lookups (assemblies, BioSamples, BioProjects, SRA runs, GenBank). |
| `test_app.py`, `test_records.py`, `test_genomics.py`, `test_signin.py`, `test_password_reset.py`, `test_backup_restore.py`, `test_stage1.py`, `test_stage2.py`, `test_ncbi.py`, `test_concurrent.py` | Automated tests (each ends with "All checks passed."). |
| `test_accessibility.py`, `load_test.py` | Browser checks of every main page, and a 50,000-record load test. |
| `docs/SECURITY_REVIEW_BRIEF.md` | What an independent security reviewer should look at. |

## Notes & caveats

- **3D preview** uses Google `<model-viewer>` loaded from a CDN, so interactive
  3D preview needs internet on the *viewing* machine. Without it, the rest of
  the app still works and STL/GLB files remain downloadable.
- **Photo-driven models are visual estimates**, not calibrated measurements --
  useful for review and discussion, not a substitute for direct plate reading.
- **Example strains are illustrative and opt-in**: offered as a checkbox at
  `/signup` ("include a few example strains"), not auto-seeded any more, so
  a fresh lab starts with an empty catalog unless it asks for them. Confirm
  accessions/brewing values against real strain records if you do include
  them. The Bacillus subtilis ATCC 6633 entry is a validation/QC panel
  example, separate from the general library.
- **Backup** = `python backup.py --verify`, or copy `microbe_catalog.db` + `uploads/` + `models/` (every
  lab's accounts, source-labs list, and catalog data all live in
  `microbe_catalog.db` too, so a copy of it covers all of it, for every lab
  on the install).
- To start fresh: delete `microbe_catalog.db`; the app rebuilds on next
  launch, with no labs signed up yet and an empty catalog.

## Adding shape configs for new species

The fallback chain in `shape_config.py` means 3D generation never silently
does nothing, but for a nicer result you can add a precise entry to
`BUILTIN_SHAPES`: map `(genus, species)` to a `cell` (ellipsoid / rod /
coccus) and `colony` (flat / raised / convex / umbonate / crateriform) shape.
Or set a per-strain override in a species's `shape_config` field (JSON with
the same `cell`/`colony` structure).

## Before you rely on it

This software is shared free of charge under the MIT licence, with no warranty
of any kind. Please read this section before you store anything important in it.

**Where the data lives.** The database, photographs and models are stored on
the computer or server that runs the application, and nowhere else. There are
three common set-ups. On one laboratory computer or a lab network, the data stay
inside the laboratory. On a rented or cloud server, the data are on that server
and in the care of its provider, so check where the provider stores data, how it
is protected and what its terms say, particularly for personal or commercially
sensitive data. If someone else runs the installation for you, that person can
open the files directly, including the data of every laboratory on a shared
installation; the separation between laboratories protects them from each other,
not from whoever manages the server. The only data that leave the installation
are those sent to an external language-model provider if the optional AI
features are switched on, and copies you export or back up yourselves.

**Who is responsible for the data.** Each installation is run by the person or
organisation that installed it. Your database, photos and models stay on your
own computer or server. The author has no access to them, cannot see them, and
cannot recover them. Whoever runs an installation is responsible for the data in
it, for who is allowed to reach it, and for following the laws and lab rules
that apply to them, including rules on personal data (user names and email
addresses are stored for each account).

**No liability.** The author and contributors are not liable for lost, damaged
or wrongly recorded data, for unauthorised access, leaks or breaches of an
installation, for wrong decisions made from what the app shows, or for any
other loss that results from using the software. This applies whether the
installation is yours, a colleague's or a hosted copy someone else runs. The
full wording is in the `LICENSE` file.

**What you should do**
- **Back up.** Run `python backup.py` on a schedule and keep copies on a
  different disk or machine. Restore a backup once in a while to check that it
  works. A backup stored only on the same disk does not survive that disk failing.
- **Keep it private.** Use strong passwords. Do not expose the development
  server (`python app.py`) to the internet. If people outside your building need
  access, use a production server with HTTPS, as described under "Deploying for
  real use".
- **Protect the secret files.** Never share or publish `.env`, `.secret_key` or
  the `.db` file.
- **Update.** New versions fix problems. Back up first, then follow the upgrade
  steps below.
- **Check what matters.** The app is a record keeping aid. It is not an
  accredited quality system, and its plate analysis and 3D models are not
  calibrated measurements. Confirm anything that affects a decision, a
  customer or a regulator.

**Reporting a problem.** If you find a security problem, please do not post it
publicly. Follow the steps in `SECURITY.md`. Ordinary bugs and ideas are
welcome as issues on the repository.

## Licence

Released under the MIT licence. See the `LICENSE` file. You may use, copy,
change and share it, including in your own lab or business, as long as the
licence notice stays with it. It comes with no warranty.

## How to cite

If you use BenchStock in your work, please cite it as:

> Fajoyegbe, E. (2026). BenchStock: an open, self-hosted stock, sample and
> project manager for research laboratories (Version 5.8.0) [Computer
> software]. Zenodo. https://doi.org/10.5281/zenodo.25734816

Each release is archived on Zenodo with its own DOI. The line above cites
version 5.8.0. To cite the software in general, whichever version a reader
ends up with, use the concept DOI, which always resolves to the newest
release: https://doi.org/10.5281/zenodo.25734815

## Feedback and contributions

Bug reports, feature ideas and questions are welcome. Open an issue on the
repository, or use the Contact page in the app. If you add a feature, run the
test files first (`python test_app.py`, `test_records.py`, `test_genomics.py`, `test_signin.py`,
`test_password_reset.py`, `test_backup_restore.py`, `test_stage1.py`, `test_stage2.py`, `test_ncbi.py`,
`test_concurrent.py`) and make sure each ends with "All checks passed."
`test_accessibility.py` and `load_test.py` need Playwright; GitHub runs all of
them, and builds and starts the Docker image, on every change.

