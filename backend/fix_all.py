from pathlib import Path

p = Path(r"E:\jarvis-app\backend\main.py")
lines = p.read_text(encoding="utf-8").splitlines()
out = []
indent = 0

for raw in lines:
s = raw.strip()
if not s:
    out.append("")
    continue
if raw.startswith(("def ", "async def ", "class ", "@", "import ", "from ", "#")):
    out.append(s)
    indent = 4 if raw.startswith(("def ", "async def ", "class ")) else 0
    continue
cur_indent = len(raw) - len(raw.lstrip(" "))
if cur_indent == 0 and indent > 0:
    out.append((" " * indent) + s)
else:
    out.append(raw)
if s.endswith(":"):
    indent = max(indent, cur_indent + 4) if cur_indent > 0 else 4

p.write_text("\n".join(out) + "\n", encoding="utf-8")
print("DONE")
