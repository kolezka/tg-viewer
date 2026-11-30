#!/usr/bin/env bun
import { spawn } from "bun";

const contract = new URL("../../openapi.json", import.meta.url);
const proc = spawn(["bunx", "--no-install", "openapi-typescript", contract.pathname, "-o", "src/api/types.ts"], {
  stdout: "inherit",
  stderr: "inherit",
});
process.exit(await proc.exited);
