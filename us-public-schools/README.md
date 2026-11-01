# us-public-schools

Builds a directory of **US public schools** from the US Department of Education's
public NCES data: the full school list from the
[ELSI table generator](https://nces.ed.gov/ccd/elsi/tableGenerator.aspx), then each
school's detail page from the
[NCES school search](https://nces.ed.gov/ccd/schoolsearch/). Results are upserted into
MongoDB, one document per school.

> **Data → [replyre/Scraped-data/us-public-schools](https://github.com/replyre/Scraped-data/tree/main/us-public-schools)** *(private)*

No API key and no login. The data is public government data, published for reuse.

---

## What it collects

Per school, keyed by NCES school ID:

| Field | Example shape |
|---|---|
| `schoolId`, `ncesSchoolId`, `stateSchoolId` | `000000000000`, `XX-0000-0000` |
| `schoolName` | Title-cased school name |
| `districtName`, `ncesDistrictId`, `stateDistrictId` | District and its IDs |
| `mailingAddress`, `physicalAddress` | Street, city, state, ZIP |
| `phone` | `(000)000-0000` |
| `type`, `status`, `charter` | e.g. `Regular school`, `Open`, `No` |
| `supervisoryUnion` | Usually `N/A` |
| `gradeSpanLow`, `gradeSpanHigh` | e.g. `6`, `8` |
| `website` | School or district site |
| `totalStudents`, `fteTeachers`, `studentTeacherRatio` | **Misaligned. See Known issues** |
| `updatedAt` | Set by `pipeline.js` on every upsert |

## Files

| File | What it does |
|---|---|
| `scrape-elsi.js` | Pages through the ELSI table generator (all states) and extracts `schoolId` + `schoolName`. Run standalone, it probes the endpoint, fetches pages `START_PAGE`–`END_PAGE` and writes `schools.json` / `schools.csv`. Exports `fetchSchoolsPage(page)`. |
| `fetch-school-details.js` | Fetches and parses one school's NCES detail page. Run standalone, it reads `schools.json` and writes `school-details.json` for `MAX_COUNT` schools from `START_INDEX`. Exports `fetchDetail(name, id)`. |
| `pipeline.js` | The real run: for each ELSI page in `START_PAGE`–`END_PAGE`, fetch the list, fetch every school's details, upsert into MongoDB on `schoolId` (unique index). |

## Run it

Needs Node **22.9+** (for `--env-file-if-exists`).

```bash
npm install

# 1. small local test, no database
npm run list       # pages 1–2 → schools.json, schools.csv
npm run details    # first 10 schools → school-details.json

# 2. full pipeline into MongoDB
#    create .env first, see below
npm run pipeline
```

`.env` (gitignored, never commit it):

```
MONGO_URI=mongodb+srv://<user>:<password>@<cluster-host>
MONGO_DB=k12
MONGO_COLLECTION=public-schools
```

Without `MONGO_URI` the pipeline falls back to a local `mongodb://127.0.0.1:27017`.

Page range is set at the top of `pipeline.js` (`START_PAGE`, `END_PAGE`). ELSI had
about 1,013 pages of 100 schools when this was written. The upsert is idempotent, so
re-running a range is safe. To resume, set `START_PAGE` to the last page that finished.

## How it works

- **ELSI** is an ASP.NET page. A plain POST to `tableGenerator.aspx/GetTable` with the
  JSON payload in `BASE_PAYLOAD` returns `{ d: { sTableData: "<html table>" } }`. The
  scraper keeps a cookie jar and warms up the session with one GET first. The column
  codes in `lColumnsSelected` pick which ELSI columns come back. School ID is column 4.
- **Detail pages** are served as ISO-8859-1, so they are fetched as raw bytes and
  decoded with `iconv-lite` before parsing, not as UTF-8.
- **Politeness:** `bottleneck` caps requests (1/s in the pipeline and list scraper,
  3/s in the standalone detail scraper), and `p-retry` backs off exponentially on
  429/5xx. Other 4xx errors are not retried because they mean the payload is wrong.

## Known issues

- **The three "school details" fields are shifted by one block.** The detail parser
  reads the wrong section, so `totalStudents` holds the county (`County: …`),
  `fteTeachers` holds the locale (`Locale: …`), and `studentTeacherRatio` holds the
  enrollment (`Total Students: …`). Teacher FTE and the ratio are never captured. This
  was seen in every row of the 10-row test run. Fix the selector in `extractDetail()`
  before relying on these fields, and re-run if the data matters.
- **Grade span is sometimes empty.** The regex expects `<low> - <high>` with numeric or
  `PreK`/`Kindergarten` ends. Spans like `KG-5` or a single grade don't match.
- **Addresses lose the line break,** so street and city run together
  (`1 Main StreetSpringfield XX, 00000`).
- **`website` can come back empty** when the detail page has no link.
- The detail lookup searches by school name **and** ID. If NCES renames a school, the
  name half can miss.
