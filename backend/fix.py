from pathlib import Path

p = Path(r"E:\jarvis-app\backend\main.py")
lines = p.read_text(encoding="utf-8").splitlines()
out = []
need_indent = False

for line in lines:
s = line.strip()
if not s:
    out.append("")
    continue
if line.startswith(("def ", "async def ", "class ", "@", "import ", "from ", "#")):
    out.append(s)
    need_indent = line.startswith(("def ", "async def ", "class "))
    continue
if need_indent and not line.startswith(" "):
    out.append("    " + s)
else:
    out.append(line)

p.write_text("\n".join(out) + "\n", encoding="utf-8")
print("ALL_FIXED")
