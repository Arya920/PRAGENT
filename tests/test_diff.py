from pragent.diff import parse_patch
from tests.conftest import pr_files

MULTI_HUNK = """@@ -1,3 +1,4 @@
 import os
+import sys
 
 def a():
@@ -10,2 +11,3 @@ def b():
     x = 1
+    y = 2
     return x"""


def test_multi_hunk_line_numbers():
    parsed = parse_patch(MULTI_HUNK)
    assert parsed.added_lines == {2: "import sys", 12: "    y = 2"}
    assert parsed.additions == 2 and parsed.deletions == 0
    assert "L12 +     y = 2" in parsed.numbered()


def test_trailing_newline_only_change_is_ignored():
    patch = "@@ -1,2 +1,2 @@\n a = 1\n-b = 2\n\\ No newline at end of file\n+b = 2"
    parsed = parse_patch(patch)
    assert parsed.added_lines == {}
    assert parsed.whitespace_only
    assert parsed.additions == 0 and parsed.deletions == 0


def test_reindent_is_whitespace_only():
    parsed = parse_patch("@@ -1,1 +1,1 @@\n-  return x\n+    return x")
    assert parsed.whitespace_only and parsed.added_lines == {}


def test_real_bad_pr_patch():
    parsed = parse_patch(pr_files(1)[0]["patch"])
    added = parsed.added_lines
    assert added[48].strip() == '@app.delete("/tickets/<int:ticket_id>")'
    assert added[50].strip().startswith("print(")
    assert 52 not in added                      # blank line
    assert 65 not in added                      # trailing-newline-only change at end of file
    assert sorted(added) == [48, 49, 50, 51]


def test_chunks_split_large_hunks_and_keep_numbers():
    body = "\n".join(f"+line {i}" for i in range(1, 201))
    parsed = parse_patch(f"@@ -0,0 +1,200 @@\n{body}")
    chunks = parsed.chunks(800)
    assert len(chunks) > 1
    numbered = "\n".join(parsed.numbered(c) for c in chunks)
    assert "L1 + line 1" in numbered and "L200 + line 200" in numbered
    assert all(len(parsed.numbered(c)) <= 900 for c in chunks)


def test_no_patch():
    assert parse_patch(None).added_lines == {}
