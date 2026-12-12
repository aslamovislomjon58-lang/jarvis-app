from pathlib import Path

p = Path(r"E:\jarvis-app\backend\main.py")
lines = p.read_text(encoding="utf-8").splitlines()
out = []
cur_indent = 0
expect_block = False

for raw in lines:
    s = raw.strip()
    if not s:
        out.append("")
        continue
    if raw.startswith(("def ", "async def ", "class ", "@", "import ", "from ", "#")):
        out.append(s)
        cur_indent = 0
        expect_block = raw.startswith(("def ", "async def ", "class "))
        continue
    leading = len(raw) - len(raw.lstrip(" "))
    if expect_block:
        line_indent = 4 if leading == 0 else leading
        expect_block = False
    elif leading == 0 and cur_indent > 0:
        line_indent = cur_indent
    else:
        line_indent = leading

    out.append((" " * line_indent) + s)
    if s.endswith(":"):
        cur_indent = line_indent + 4
    else:
        cur_indent = line_indent

p.write_text("\n".join(out) + "\n", encoding="utf-8")
print("FIXED_OK")