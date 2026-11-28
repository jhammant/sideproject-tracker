-- Side Project Tracker Item: opens sideprojects-item://open?kind=task&id=313 links from the Side Project Tracker
-- It hands the link to item_open.py, which checks it with the tracker and starts, or finds and
-- brings forward, that item's one Claude Code session in herdr. Built by tools/item-handler/build.sh.
-- Load the URL event and shell command terminology explicitly, including for headless builds.
using terms from application "/System/Library/ScriptingAdditions/StandardAdditions.osax"
  on open location theURL
    do shell script quoted form of "@PYTHON@" & " " & quoted form of "@ITEM_OPEN@" & " open-url " & quoted form of theURL & " >> \"$HOME/Library/Logs/sideprojects-item.log\" 2>&1 &"
  end open location
end using terms from
