// Construit le backend Python en exécutable autonome (PyInstaller) et le place
// là où Tauri l'attend : desktop/src-tauri/binaries/astra-backend-<triple>[.exe].
// L'utilisateur final n'a donc besoin ni de Python ni de ses dépendances.
import { execFileSync } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, rmSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const backend = join(root, "backend");
const isWin = process.platform === "win32";
const venvPy = join(backend, ".venv", isWin ? "Scripts/python.exe" : "bin/python");
const python = process.env.ASTRA_PYTHON || (existsSync(venvPy) ? venvPy : isWin ? "python" : "python3");

const rustInfo = execFileSync("rustc", ["-vV"], { encoding: "utf8" });
const triple = process.env.ASTRA_TARGET_TRIPLE || /host: (\S+)/.exec(rustInfo)[1];
const ext = isWin ? ".exe" : "";

console.log(`→ PyInstaller (${python}) pour ${triple}`);
rmSync(join(backend, "build"), { recursive: true, force: true });
rmSync(join(backend, "dist"), { recursive: true, force: true });
const sep = isWin ? ";" : ":";
execFileSync(
  python,
  [
    "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile",
    "--name", "astra-backend",
    "--collect-data", "jsonschema_specifications",
    "--hidden-import", "keyring.backends.macOS",
    "--hidden-import", "keyring.backends.Windows",
    "--add-data", `astra_backend/schemas${sep}astra_backend/schemas`,
    "--exclude-module", "websockets",
    "--exclude-module", "pytest",
    "pyinstaller_entry.py",
  ],
  { cwd: backend, stdio: "inherit" },
);

const outDir = join(root, "desktop", "src-tauri", "binaries");
mkdirSync(outDir, { recursive: true });
const target = join(outDir, `astra-backend-${triple}${ext}`);
copyFileSync(join(backend, "dist", `astra-backend${ext}`), target);
console.log(`✓ sidecar : ${target}`);
