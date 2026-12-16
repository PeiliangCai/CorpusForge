import { execFile } from "node:child_process";
import { mkdir, mkdtemp, readFile, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { promisify } from "node:util";
import { Value } from "typebox/value";

const execFileAsync = promisify(execFile);
const archive = new URL("../third_party/trueopt-v1.0.0-deploy-no-mcp-20260929-133402.zip", import.meta.url);

export const trueOptRelease = Object.freeze({
  release: "v1.0.0-deploy-no-mcp",
  packageDate: "2026-09-29",
  modelingAgent: "@earendil-works/pi-modeling-agent@1.0.0",
  archive: archive.pathname.split("/").at(-1),
  sha256: "1c841210041dd4e2d2c501d6032bb4b9515bddc590f207507260b266e18b9d12",
  typebox: "1.3.27",
});

async function loadModules() {
  const typeboxRoot = new URL("../", import.meta.resolve("typebox"));
  const typebox = JSON.parse(await readFile(new URL("package.json", typeboxRoot), "utf8"));
  if (typebox.name !== "typebox" || typebox.version !== trueOptRelease.typebox) {
    throw new Error(`TrueOpt requires typebox@${trueOptRelease.typebox}`);
  }
  const root = await mkdtemp(join(tmpdir(), "corpusforge-trueopt-"));
  try {
    await execFileAsync("python3", [
      fileURLToPath(new URL("./extract.py", import.meta.url)),
      fileURLToPath(archive),
      trueOptRelease.sha256,
      root,
    ]);
    await mkdir(join(root, "node_modules"));
    await symlink(fileURLToPath(typeboxRoot), join(root, "node_modules", "typebox"), "junction");
    await writeFile(join(root, "package.json"), '{"type":"module"}\n');
    const source = (name) => import(pathToFileURL(join(root, name)));
    const [{ ModelDocumentSchema }, { validateModel }, { compileModel }, artifacts] = await Promise.all([
      source("schema.ts"),
      source("validation.ts"),
      source("compiler.ts"),
      source("artifacts.ts"),
    ]);
    return { ModelDocumentSchema, validateModel, compileModel, ...artifacts };
  } finally {
    await rm(root, { recursive: true, force: true });
  }
}

let modules;

export function loadTrueOpt() {
  modules ??= loadModules().catch((error) => {
    modules = undefined;
    throw error;
  });
  return modules;
}

export async function inspectTrueOptModel(model) {
  const { ModelDocumentSchema, validateModel, compileModel, computeModelHash } = await loadTrueOpt();
  if (!Value.Check(ModelDocumentSchema, model)) {
    return {
      schemaValid: false,
      valid: false,
      diagnostics: [...Value.Errors(ModelDocumentSchema, model)].map(({ instancePath, message }) => ({
        severity: "error",
        code: "schema_validation",
        path: instancePath || "/",
        message,
      })),
    };
  }
  const validation = validateModel(model);
  if (!validation.valid) return { schemaValid: true, ...validation };
  const latex = compileModel(model);
  return { schemaValid: true, ...validation, latex, modelHash: computeModelHash(model, latex) };
}
