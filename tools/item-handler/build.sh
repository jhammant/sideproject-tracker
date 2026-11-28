#!/bin/bash
# Builds "Side Project Tracker Item.app", the Mac's handler for the tracker's sideprojects-item:// links: an
# AppleScript applet (osacompile) whose Info.plist claims the URL scheme,
# runs with no Dock icon (LSUIElement), is signed ad hoc again after the plist change, and is registered with Launch
# Services. The applet only hands the link to item_open.py (`open-url`), which does every check.
#
#   tools/item-handler/build.sh                  build into ~/Applications and register the scheme (the deploy step)
#   tools/item-handler/build.sh --check          compile the AppleScript only (a .scpt in a temp folder): no app, no
#                                                registration; what the tests run
#   tools/item-handler/build.sh --print          print the AppleScript and the Info.plist changes; touches nothing
#   --dest DIR  --item-open PATH  --python PATH  --no-register
#
# item_open.py defaults to the live skill (~/.claude/skills/sideproject, a link into the tracker's main checkout),
# never a worktree. Python: Homebrew's when present, else the Mac's own (item_open.py runs on either).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
NAME="Side Project Tracker Item"
BUNDLE_ID="com.example.sideprojects-item"
SCHEME="sideprojects-item"
URL_NAME="Side Project Tracker item session"
DEST="$HOME/Applications"
ITEM_OPEN="$HOME/.claude/skills/sideproject/scripts/item_open.py"
PYTHON=""
MODE="build"
REGISTER=1
LSREGISTER="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
PB="/usr/libexec/PlistBuddy"

while [ $# -gt 0 ]; do
  case "$1" in
    --check) MODE="check" ;;
    --print) MODE="print" ;;
    --no-register) REGISTER=0 ;;
    --dest) DEST="$2"; shift ;;
    --item-open) ITEM_OPEN="$2"; shift ;;
    --python) PYTHON="$2"; shift ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

if [ -z "$PYTHON" ]; then
  if [ -x /opt/homebrew/bin/python3 ]; then PYTHON=/opt/homebrew/bin/python3; else PYTHON=/usr/bin/python3; fi
fi
for value in "$PYTHON" "$ITEM_OPEN" "$DEST"; do
  case "$value" in
    /*) ;;
    *) echo "not an absolute path: $value" >&2; exit 2 ;;
  esac
  # Refused: what would break the AppleScript string (" and \), or the sed that puts the paths in (its | delimiter,
  # the @ of the tokens, and &, which sed's replacement reads as the matched token), and a newline.
  case "$value" in
    *'"'*|*'\'*|*'@'*|*'|'*|*'&'*|*$'\n'*) echo "a path the AppleScript cannot carry safely: $value" >&2; exit 2 ;;
  esac
done

render() {
  sed -e "s|@PYTHON@|$PYTHON|g" -e "s|@ITEM_OPEN@|$ITEM_OPEN|g" "$HERE/handler.applescript"
}

# osacompile's applet has no CFBundleIdentifier on current macOS (seen on 27.2, 23 Nov 2026), so `Set` would fail:
# it is removed first, like the other two keys, and added.
PLIST_CHANGES=(
  "Add :CFBundleIdentifier string $BUNDLE_ID"
  "Add :CFBundleURLTypes array"
  "Add :CFBundleURLTypes:0 dict"
  "Add :CFBundleURLTypes:0:CFBundleURLName string $URL_NAME"
  "Add :CFBundleURLTypes:0:CFBundleURLSchemes array"
  "Add :CFBundleURLTypes:0:CFBundleURLSchemes:0 string $SCHEME"
  "Add :LSUIElement bool true"
)

if [ "$MODE" = "print" ]; then
  echo "# $NAME.app -> $DEST"
  echo "# AppleScript:"
  render
  echo "# Info.plist (PlistBuddy):"
  printf '%s\n' "${PLIST_CHANGES[@]}"
  echo "# then: codesign --force --sign - ; lsregister -f (unless --no-register)"
  exit 0
fi

WORK="$(mktemp -d "${TMPDIR:-/tmp}/sideprojects-item.XXXXXX")"
trap 'rm -r -- "$WORK"' EXIT
render > "$WORK/handler.applescript"

if [ "$MODE" = "check" ]; then
  osacompile -o "$WORK/handler.scpt" "$WORK/handler.applescript"
  echo "ok: the handler compiles (python $PYTHON, item_open $ITEM_OPEN)"
  exit 0
fi

[ -f "$ITEM_OPEN" ] || { echo "item_open.py is not at $ITEM_OPEN" >&2; exit 1; }
[ -x "$PYTHON" ] || { echo "no Python at $PYTHON" >&2; exit 1; }
"$PYTHON" "$ITEM_OPEN" --help >/dev/null || { echo "item_open.py does not run under $PYTHON" >&2; exit 1; }

BUILT="$WORK/$NAME.app"
osacompile -o "$BUILT" "$WORK/handler.applescript"
for key in CFBundleIdentifier CFBundleURLTypes LSUIElement; do   # each may or may not be in a fresh applet
  "$PB" -c "Delete :$key" "$BUILT/Contents/Info.plist" 2>/dev/null || true
done
for change in "${PLIST_CHANGES[@]}"; do
  "$PB" -c "$change" "$BUILT/Contents/Info.plist"
done
codesign --force --sign - "$BUILT"

APP="$DEST/$NAME.app"
mkdir -p "$DEST"
if [ -e "$APP" ]; then
  [ -f "$APP/Contents/Resources/Scripts/main.scpt" ] || { echo "$APP is not an earlier build of this app: left alone" >&2; exit 1; }
  rm -r -- "$APP"
fi
ditto "$BUILT" "$APP"
echo "built: $APP"

if [ "$REGISTER" = 1 ]; then
  "$LSREGISTER" -f "$APP"
  echo "registered: $SCHEME:// opens $APP"
fi
