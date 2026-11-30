#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "Uso: $0 NOVA_VERSAO [MENSAGEM_CHANGELOG]" >&2
  exit 1
}

[[ $# -ge 1 ]] || usage
new_version="$1"
changelog_message="${2:-Atualização de manutenção}"

if ! [[ "$new_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "Versão inválida: $new_version (esperado X.Y.Z)" >&2
  exit 1
fi

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$root"

current_version=$(python3 - <<'PY'
import tomllib, pathlib
data = tomllib.loads(pathlib.Path('pyproject.toml').read_text())
print(data['project']['version'])
PY
)

if [[ "$current_version" == "$new_version" ]]; then
  echo "Versão já é $new_version" >&2
  exit 1
fi

files=(pyproject.toml fedora_store/app.py README.md packaging/fedora-store.spec)

for f in "${files[@]}"; do
  [[ -f "$f" ]] || { echo "Arquivo ausente: $f" >&2; exit 1; }
done

# Validate current version is present where expected.
grep -q "version = \"$current_version\"" pyproject.toml || { echo "pyproject.toml divergente" >&2; exit 1; }
grep -q "APP_VERSION = \"$current_version\"" fedora_store/app.py || { echo "app.py divergente" >&2; exit 1; }
grep -q "fedora-store-$current_version-1.noarch.rpm" README.md || { echo "README.md divergente" >&2; exit 1; }
grep -q "^Version:[[:space:]]*$current_version$" packaging/fedora-store.spec || { echo "spec Version divergente" >&2; exit 1; }

python3 - "$current_version" "$new_version" "$changelog_message" <<'PY'
import pathlib, re, sys, datetime
old, new, msg = sys.argv[1], sys.argv[2], sys.argv[3]
root = pathlib.Path('.')

def replace(path, pattern, repl, count=1):
    p = root / path
    text = p.read_text()
    new_text, n = re.subn(pattern, repl, text, count=count, flags=re.M)
    if n != count:
        raise SystemExit(f'{path}: esperado {count} substituição(ões), obtido {n}')
    p.write_text(new_text)

replace('pyproject.toml', rf'^version = "{re.escape(old)}"$', f'version = "{new}"')
replace('fedora_store/app.py', rf'^APP_VERSION = "{re.escape(old)}"$', f'APP_VERSION = "{new}"')
replace('README.md', re.escape(f'fedora-store-{old}-1.noarch.rpm'), f'fedora-store-{new}-1.noarch.rpm')
replace('packaging/fedora-store.spec', rf'^Version:\s*{re.escape(old)}$', f'Version:        {new}')

spec = root / 'packaging/fedora-store.spec'
text = spec.read_text()
date = datetime.datetime.now().strftime('%a %b %d %Y')
entry = f"* {date} Fedora Store contributors <maintainers@fedorastore.invalid> - {new}-1\n- {msg}\n"
if '%changelog' not in text:
    raise SystemExit('spec sem %changelog')
spec.write_text(text.replace('%changelog\n', '%changelog\n' + entry, 1))
PY

# Validate old version is gone from source files, excluding spec changelog history.
if grep -nF "$current_version" pyproject.toml fedora_store/app.py README.md; then
  echo "Versão antiga ainda presente em arquivos fonte" >&2
  exit 1
fi
if awk '/^%changelog/{exit} {print}' packaging/fedora-store.spec | grep -nF "$current_version"; then
  echo "Versão antiga ainda presente antes do changelog no spec" >&2
  exit 1
fi
if ! grep -q "^Version:[[:space:]]*$new_version$" packaging/fedora-store.spec; then
  echo "Spec não atualizado" >&2
  exit 1
fi

echo "Versão atualizada: $current_version -> $new_version"
