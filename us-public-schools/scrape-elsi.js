// scrape-elsi.js
import axios from "axios";
import { wrapper } from "axios-cookiejar-support";
import { CookieJar } from "tough-cookie";
import Bottleneck from "bottleneck";
import pRetry from "p-retry";
import * as cheerio from "cheerio";
import fs from "fs";

const ENDPOINT = "https://nces.ed.gov/ccd/elsi/tableGenerator.aspx/GetTable";

// Provided payload template (adjust columns/filters as needed)
const BASE_PAYLOAD ={sLevel:'PublicSchool',lColumnsSelected:["staticName","defaultName","13403","13392","53505","53077","53281","53047","53046","53068","53053","53070"],lFilterNames:[["State","Static"]],lFilterData:[["allplus"]],lFilterYears:[[]],lFilterMasterData:[[]],sPageNumber:'1',sSortColumn:'staticName',sSortDirection:'ASC',sGroupByColumn:'0',sNYCMerged:'false'}
const START_PAGE = 1;
const END_PAGE = 2;

// Tune these for rate limits
const REQUESTS_PER_SECOND = 1;       // conservative
const MAX_CONCURRENCY = 1;           // sequential
const MAX_RETRIES = 5;               // exponential backoff retries

const limiter = new Bottleneck({
  reservoir: REQUESTS_PER_SECOND,           // initial tokens
  reservoirRefreshAmount: REQUESTS_PER_SECOND,
  reservoirRefreshInterval: 1000,           // per second
  maxConcurrent: MAX_CONCURRENCY,
});

const jar = new CookieJar();
const client = wrapper(axios.create({
  timeout: 60000,
  headers: {
    "Content-Type": "application/json; charset=utf-8",
    "X-Requested-With": "XMLHttpRequest",
    "Origin": "https://nces.ed.gov",
    "Referer": "https://nces.ed.gov/ccd/elsi/tableGenerator.aspx",
    "User-Agent":
      "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36",
    "Accept": "application/json, text/javascript, */*; q=0.01",
  },
  jar,
  withCredentials: true,
}));

async function probeOnce() {
  const payload = buildPayload(1);
  const candidates = [
    payload,
    { sParams: JSON.stringify(payload) },
    { parameters: JSON.stringify(payload) },
  ];
  // warm-up: establish ASP.NET cookies/session
  try {
    await client.get("https://nces.ed.gov/ccd/elsi/tableGenerator.aspx?agree=0");
  } catch {}
  for (const body of candidates) {
    try {
      const res = await client.post(ENDPOINT, body);
      const text =  res.data;
      console.log("red", text.d.sTableData?.slice(0, 1000));
      console.log("Probe success: status", res.status, "len", text.length);
    //   console.log(text.d.sTableData?.slice(0, 1000));
      return true;
    } catch (e) {
      const status = e?.response?.status;
      const data = e?.response?.sTableData;
      const preview = typeof data === "string" ? data : data ? JSON.stringify(data) : "";
      console.error("Probe attempt failed", body?.sParams ? "sParams" : body?.parameters ? "parameters" : "raw", status || "no-status");
      if (preview) console.error(preview.slice(0, 500));
    }
  }
  return false;
}

function buildPayload(pageNumber) {
  return {
    ...BASE_PAYLOAD,
    sPageNumber: String(pageNumber),
  };
}

function extractSchoolsFromHtml(html) {
  const $ = cheerio.load(html);
  const rows = [];
  $("#tgGrid tbody tr").each((_, tr) => {
    const $tr = $(tr);
    const name = $tr.find("td:first-child a").first().text().trim();
    const schoolId = $tr.find("td:nth-child(4)").first().text().trim();
    if (name && schoolId) {
      rows.push({ schoolId, schoolName: name });
    }
  });
  return rows;
}

export async function fetchSchoolsPage(pageNumber) {
  const payload = buildPayload(pageNumber);

  const doRequest = async () => {
    
    const res = await client.post(ENDPOINT, payload);
    // ASP.NET often wraps HTML result in { d: "<html...>" } or returns raw HTML
    
    const html =
      res.data?.d?.sTableData ?? "";

    if (!html || typeof html !== "string") {
      const s = JSON.stringify(res.data).slice(0, 200);
      throw new Error(`Unexpected response shape for page ${pageNumber}: ${s}`);
    }

    const schools = extractSchoolsFromHtml(html);
    return schools;
  };

  return limiter.schedule(() =>
    pRetry(doRequest, {
      retries: MAX_RETRIES,
      factor: 2,
      minTimeout: 1000,
      maxTimeout: 15000,
      randomize: true,
      onFailedAttempt: (err) => {
        const status = err?.response?.status;
        // Treat 429/5xx as retryable
        if (status && status >= 400 && status < 500 && status !== 429) {
          // likely not retryable (bad payload)
          err.retriesLeft = 0;
        }
        const body = err?.response?.data;
        const bodyPreview =
          typeof body === "string"
            ? body.slice(0, 200)
            : body
            ? JSON.stringify(body).slice(0, 200)
            : "";
        console.warn(
          `Page ${pageNumber} attempt ${err.attemptNumber} failed${
            status ? ` (status ${status})` : ""
          }. Retries left: ${err.retriesLeft}. ${err.message} ${
            bodyPreview ? `| body: ${bodyPreview}` : ""
          }`
        );
      },
    })
  );
}

async function main() {
  const schoolIdToSchool = new Map();

  // Single-call probe and exit for debugging
  const ok = await probeOnce();
  if (!ok) {
    console.error("Probe failed for all request body formats.");
    return;
  }

  for (let page = START_PAGE; page <= END_PAGE; page++) {
    try {
      const schools = await fetchSchoolsPage(page);
      if (schools.length === 0) {
        console.log(`Page ${page}: 0 rows. Stopping early.`);
        break;
      }
      for (const s of schools) {
        if (!schoolIdToSchool.has(s.schoolId)) schoolIdToSchool.set(s.schoolId, s);
      }
      console.log(`Page ${page}: +${schools.length} (total unique: ${schoolIdToSchool.size})`);
    } catch (e) {
      console.error(`Page ${page} failed after retries:`, e.message);
      // Continue to next page (or choose to break if you prefer hard-fail)
    }
  }

  // Write outputs
  const arr = Array.from(schoolIdToSchool.values());
  fs.writeFileSync("schools.json", JSON.stringify(arr, null, 2));
  const csvLines = [
    "School ID,School Name",
    ...arr.map((s) => `${s.schoolId},"${s.schoolName.replace(/"/g, '""')}"`),
  ];
  fs.writeFileSync("schools.csv", csvLines.join("\n"));

  console.log(`Done. Wrote ${arr.length} unique schools to schools.json and schools.csv`);
}

main().catch((e) => {
  console.error("Fatal error:", e);
  process.exit(1);
});