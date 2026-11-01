// pipeline.js
import Bottleneck from "bottleneck";
import { MongoClient } from "mongodb";
import { fetchSchoolsPage } from "./scrape-elsi.js";
import { fetchDetail } from "./fetch-school-details.js";

// -------- Config --------
const START_PAGE = 268;
const END_PAGE = 500; // set to 1013 for full run
const REQUESTS_PER_SECOND = 1; // polite
const CONCURRENCY = 1;

// Mongo
const MONGO_URI = process.env.MONGO_URI || "mongodb://127.0.0.1:27017";
const DB_NAME = process.env.MONGO_DB || "k12";
const COLLECTION = process.env.MONGO_COLLECTION || "public-schools";

const limiter = new Bottleneck({
  reservoir: REQUESTS_PER_SECOND,
  reservoirRefreshAmount: REQUESTS_PER_SECOND,
  reservoirRefreshInterval: 1000,
  maxConcurrent: CONCURRENCY,
});

async function upsertOne(coll, doc) {
  await coll.updateOne(
    { schoolId: doc.schoolId },
    { $set: doc },
    { upsert: true }
  );
}

async function main() {
  const client = new MongoClient(MONGO_URI);
  await client.connect();
  const db = client.db(DB_NAME);
  const coll = db.collection(COLLECTION);
  await coll.createIndex({ schoolId: 1 }, { unique: true });

  for (let page = START_PAGE; page <= END_PAGE; page++) {
    console.log(`Page ${page}: fetching list...`);
    let schools;
    try {
      schools = await fetchSchoolsPage(page);
    } catch (e) {
      console.error(`Page ${page} list failed:`, e.message);
      continue;
    }
    if (schools.length === 0) {
      console.log(`Page ${page}: 0 rows, stopping.`);
      break;
    }
    console.log(`Page ${page}: ${schools.length} schools. Fetching details...`);

    for (const s of schools) {
      try {
        const detail = await fetchDetail(s.schoolName, s.schoolId);
        const doc = { schoolId: s.schoolId, schoolName: s.schoolName, ...detail, updatedAt: new Date() };
        await upsertOne(coll, doc);
        console.log(`Upserted ${s.schoolId}`);
      } catch (e) {
        console.error(`Detail failed for ${s.schoolId} ${s.schoolName}:`, e.message);
      }
    }
  }

  await client.close();
  console.log("Done.");
}

main().catch((e) => {
  console.error("Fatal:", e);
  process.exit(1);
});


