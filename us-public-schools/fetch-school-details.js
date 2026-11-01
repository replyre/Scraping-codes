// fetch-school-details.js
import axios from "axios";
import Bottleneck from "bottleneck";
import pRetry from "p-retry";
import * as cheerio from "cheerio";
import fs from "fs";
import iconv from "iconv-lite";

const BASE_URL = "https://nces.ed.gov/ccd/schoolsearch/school_detail.asp";

const INPUT_FILE = "schools.json";
const OUTPUT_FILE = "school-details.json";

// Controls
const START_INDEX = 0;         // starting index within schools.json
const MAX_COUNT = 10;         // how many records to process this run; set to Infinity for all
const REQUESTS_PER_SECOND = 3; // politeness
const MAX_RETRIES = 5;

const limiter = new Bottleneck({
  reservoir: REQUESTS_PER_SECOND,
  reservoirRefreshAmount: REQUESTS_PER_SECOND,
  reservoirRefreshInterval: 1000,
  maxConcurrent: 1,
});

export function buildDetailUrl(schoolName, schoolId) {
  const params = new URLSearchParams();
  params.set("Search", "1");
  params.set("InstName", schoolName);
  params.append("SchoolType", "1");
  params.append("SchoolType", "2");
  params.append("SchoolType", "3");
  params.append("SchoolType", "4");
  params.set("SpecificSchlTypes", "all");
  params.set("IncGrade", "-1");
  params.set("LoGrade", "-1");
  params.set("HiGrade", "-1");
  params.set("ID", schoolId);
  return `${BASE_URL}?${params.toString()}`;
}

function normalizeText(t) {
  return t.replace(/\s+/g, " ").trim();
}

export function extractDetail(html) {
  const $ = cheerio.load(html);

  function pick(label) {
    const labelBold = $(`.formCol:contains('${label}')`).first();
    if (!labelBold.length) return undefined;
    const text = labelBold.clone().children().remove().end().text();
    return normalizeText(text.replace(label, ""));
  }

  // Header block values
  const schoolName = normalizeText($(".formSection.green .formCol").eq(0).text().replace(/School Name:/i, ""));
  const ncesSchoolId = normalizeText($(".formSection.green .formCol").eq(1).text().replace(/NCES School ID:/i, ""));
  const stateSchoolId = normalizeText($(".formSection.green .formCol").eq(2).text().replace(/State School ID:/i, ""));

  const districtNameLink = $(".formSection.green .formGrid").eq(1).find(".formCol").eq(0).find("a").first();
  const districtName = normalizeText(districtNameLink.text());
  const ncesDistrictId = normalizeText($(".formSection.green .formGrid").eq(1).find(".formCol").eq(1).text().replace(/NCES District ID:/i, ""));
  const stateDistrictId = normalizeText($(".formSection.green .formGrid").eq(1).find(".formCol").eq(2).text().replace(/State District ID:/i, ""));

  const mailing = normalizeText($(".formSection.green .formGrid").eq(2).find(".formCol").eq(0).text().replace(/Mailing Address:/i, ""));
  const physical = normalizeText($(".formSection.green .formGrid").eq(2).find(".formCol").eq(1).text().replace(/Physical Address:/i, ""));
  const phone = normalizeText($(".formSection.green .formGrid").eq(2).find(".formCol").eq(2).text().replace(/Phone:/i, ""));

  const type = normalizeText($(".formSection.green .formGrid").eq(3).find(".formCol").eq(0).text().replace(/Type:/i, ""));
  const status = normalizeText($(".formSection.green .formGrid").eq(3).find(".formCol").eq(1).text().replace(/Status:/i, ""));
  const charter = normalizeText($(".formSection.green .formGrid").eq(3).find(".formCol").eq(2).text().replace(/Charter:/i, ""));

  const supUnion = normalizeText($(".formSection.green .formGrid").eq(4).find(".formCol").eq(0).text().replace(/Supervisory Union #:/i, ""));
  const gradeSpanText = normalizeText($(".formSection.green .formGrid").eq(4).find(".formCol").eq(1).text().replace(/Grade Span:/i, ""));
  let gradeSpanLow, gradeSpanHigh;
  if (gradeSpanText) {
    const m = gradeSpanText.match(/(PreK|Kindergarten|\d+)[^\dK]*-\s*(\d+|12|PreK|Kindergarten)/i);
    if (m) {
      gradeSpanLow = m[1];
      gradeSpanHigh = m[2];
    }
  }
  const website = (() => {
    const a = $(".formSection.green .formGrid").eq(4).find(".formCol").eq(2).find("a").first();
    return a.attr("href") ? a.attr("href").replace(/^\/transfer\.asp\?location=/i, "") : undefined;
  })();

  // Details block (totals)
  const detailsBlock = $(".formDivider:contains('School Details')").nextAll(".formSection").first();
  const totalStudents = normalizeText(detailsBlock.find(".formGrid .formCol").eq(0).text().replace(/Total Students:/i, ""));
  const fteTeachers = normalizeText(detailsBlock.find(".formGrid .formCol").eq(1).text().replace(/Classroom Teachers \(FTE\):/i, ""));
  const studentTeacherRatio = normalizeText(detailsBlock.find(".formGrid .formCol").eq(2).text().replace(/Student\/Teacher Ratio:/i, ""));

  return {
    schoolName: schoolName || undefined,
    ncesSchoolId: ncesSchoolId || undefined,
    stateSchoolId: stateSchoolId || undefined,
    districtName: districtName || undefined,
    ncesDistrictId: ncesDistrictId || undefined,
    stateDistrictId: stateDistrictId || undefined,
    mailingAddress: mailing || undefined,
    physicalAddress: physical || undefined,
    phone: phone || undefined,
    type: type || undefined,
    status: status || undefined,
    charter: charter || undefined,
    supervisoryUnion: supUnion || undefined,
    gradeSpanLow: gradeSpanLow || undefined,
    gradeSpanHigh: gradeSpanHigh || undefined,
    website: website || undefined,
    totalStudents: totalStudents || undefined,
    fteTeachers: fteTeachers || undefined,
    studentTeacherRatio: studentTeacherRatio || undefined,
  };
}

export async function fetchDetail(schoolName, schoolId) {
  const url = buildDetailUrl(schoolName, schoolId);
  const doRequest = async () => {
    const res = await axios.get(url, { responseType: "arraybuffer" });
    // Page declares ISO-8859-1; decode accordingly
    const html = iconv.decode(Buffer.from(res.data), "ISO-8859-1");
    return extractDetail(html);
  };
  return limiter.schedule(() =>
    pRetry(doRequest, {
      retries: MAX_RETRIES,
      factor: 2,
      minTimeout: 1000,
      maxTimeout: 15000,
      randomize: true,
    })
  );
}

async function main() {
  const schools = JSON.parse(fs.readFileSync(INPUT_FILE, "utf-8"));
  const slice = schools.slice(START_INDEX, Math.min(schools.length, START_INDEX + MAX_COUNT));
  const results = [];

  for (let i = 0; i < slice.length; i++) {
    const { schoolId, schoolName } = slice[i];
    try {
      const detail = await fetchDetail(schoolName, schoolId);
      results.push({ schoolId, schoolName, ...detail });
      console.log(`Fetched ${START_INDEX + i + 1}/${schools.length}: ${schoolName} (${schoolId})`);
    } catch (e) {
      console.error(`Failed: ${schoolName} (${schoolId}) - ${e.message}`);
    }
  }

  fs.writeFileSync(OUTPUT_FILE, JSON.stringify(results, null, 2));
  console.log(`Done. Wrote ${results.length} records to ${OUTPUT_FILE}`);
}

main().catch((e) => {
  console.error("Fatal error:", e);
  process.exit(1);
});


