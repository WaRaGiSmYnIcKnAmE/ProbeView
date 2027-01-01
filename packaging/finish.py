from pathlib import Path

with open("setup.nsi", "a", encoding="utf-8") as script:
    for root in map(Path, ("ProbeView", "docs", "KEIL.md", "probeview_trace.h")):
        for path in sorted([root, *root.rglob("*")], reverse=True):
            if path == Path("ProbeView"):
                continue
            relative = path.relative_to(root) if root.name == "ProbeView" else path
            name = str(relative).replace("/", "\\").replace("$", "$$")
            command = "RMDir" if path.is_dir() else "Delete"
            print(command, '"$INSTDIR\\' + name + '"', file=script)
    print('RMDir "$INSTDIR"\nSectionEnd', file=script)
