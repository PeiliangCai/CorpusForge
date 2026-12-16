import { createHash } from "node:crypto";
import { lstat, mkdir, mkdtemp, readFile, rename, rm, writeFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { inspectTrueOptModel, loadTrueOpt, trueOptRelease } from "./upstream.mjs";

export { inspectTrueOptModel, trueOptRelease };

const archiveSchemaVersion = "t2-trueopt-archive-v1";
const artifactFiles = ["model.json", "model.tex", "manifest.json", "validation.json", "capabilities.json"];

function canonicalize(value) {
  if (Array.isArray(value)) return value.map(canonicalize);
  if (value !== null && typeof value === "object") {
    return Object.fromEntries(Object.keys(value).sort().map((key) => [key, canonicalize(value[key])]));
  }
  return value;
}

function sha256(value) {
  return createHash("sha256").update(value).digest("hex");
}

function versionOf(record) {
  return sha256(JSON.stringify(canonicalize(record)));
}

function isRecord(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function checkContext(context) {
  if (!isRecord(context) || typeof context.caseId !== "string" || !context.caseId.trim() ||
      !isRecord(context.requirementSnapshot) || !Array.isArray(context.evidence) ||
      context.evidence.some((entry) => !isRecord(entry)) || !isRecord(context.verificationRules)) {
    throw new TypeError("T2 archive context requires caseId, requirementSnapshot, evidence, and verificationRules");
  }
}

async function artifactChecksums(root) {
  const entries = await Promise.all(artifactFiles.map(async (name) => [name, sha256(await readFile(join(root, name)))]));
  return Object.fromEntries(entries);
}

export class TrueOptModelError extends Error {
  constructor(diagnostics) {
    super("TrueOpt rejected the algebraic model");
    this.name = "TrueOptModelError";
    this.diagnostics = diagnostics;
  }
}

export async function archiveT2Case(baseDirectory, { model, context }) {
  const snapshot = JSON.parse(JSON.stringify({ model, context }));
  checkContext(snapshot.context);
  const check = await inspectTrueOptModel(snapshot.model);
  if (!check.valid) throw new TrueOptModelError(check.diagnostics);

  const record = {
    schemaVersion: archiveSchemaVersion,
    upstream: trueOptRelease,
    artifactId: check.modelHash.slice(0, 16),
    modelHash: check.modelHash,
    context: snapshot.context,
  };
  const version = versionOf(record);
  const base = resolve(baseDirectory);
  const destination = join(base, version);
  await mkdir(base, { recursive: true });
  const exists = await lstat(destination).then(() => true, (error) => {
    if (error.code === "ENOENT") return false;
    throw error;
  });
  if (exists) return loadT2Case(base, version);

  const staging = await mkdtemp(join(base, ".t2-"));
  try {
    const { createModelArtifact } = await loadTrueOpt();
    const artifact = await createModelArtifact(join(staging, "trueopt"), snapshot.model);
    if (artifact.manifest.modelHash !== record.modelHash || artifact.manifest.artifactId !== record.artifactId) {
      throw new Error("TrueOpt artifact identity differs from inspection");
    }
    const manifest = { version, record, artifactSha256: await artifactChecksums(artifact.root) };
    await writeFile(join(staging, "bundle.json"), `${JSON.stringify(manifest, null, 2)}\n`, { flag: "wx" });
    try {
      await rename(staging, destination);
    } catch (error) {
      if (error.code !== "EEXIST" && error.code !== "ENOTEMPTY") throw error;
    }
  } finally {
    await rm(staging, { recursive: true, force: true });
  }
  return loadT2Case(base, version);
}

export async function loadT2Case(baseDirectory, version) {
  if (typeof version !== "string" || !/^[0-9a-f]{64}$/.test(version)) throw new TypeError("Invalid T2 archive version");
  const root = resolve(baseDirectory, version);
  if (!(await lstat(root)).isDirectory()) throw new Error("T2 archive must be a directory");
  const manifest = JSON.parse(await readFile(join(root, "bundle.json"), "utf8"));
  const { record } = manifest;
  if (manifest.version !== version || record?.schemaVersion !== archiveSchemaVersion || versionOf(record) !== version ||
      !/^[0-9a-f]{64}$/.test(record.modelHash) || record.artifactId !== record.modelHash.slice(0, 16)) {
    throw new Error("T2 archive record does not match its version");
  }
  checkContext(record.context);
  const { loadModelArtifact } = await loadTrueOpt();
  const artifact = await loadModelArtifact(join(root, "trueopt"), record.artifactId);
  if (artifact.manifest.modelHash !== record.modelHash) throw new Error("TrueOpt model hash does not match the T2 archive");
  const checksums = await artifactChecksums(artifact.root);
  for (const name of artifactFiles) {
    if (checksums[name] !== manifest.artifactSha256?.[name]) {
      throw new Error(`TrueOpt artifact file does not match the T2 archive: ${name}`);
    }
  }
  return { root, version, context: record.context, upstream: record.upstream, artifact };
}
