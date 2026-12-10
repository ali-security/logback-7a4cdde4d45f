#!/usr/bin/env python3
# seal: prints a per-module surefire summary, then one line per skipped test with
# the reason found at the skip site in the test source (@Disabled / assume*).
# Run as the last step of each test run so the report is at the end of the log.
# Modules that set disableXmlReport (logback-access) fall back to the *.txt reports.
import glob
import os
import re
import sys
import xml.etree.ElementTree as ET


def find_source(module, cls):
    top = cls.split("$")[0]
    rel = top.replace(".", "/") + ".java"
    for root in ("src/test/java", "src/main/java"):
        path = os.path.join(module, root, rel)
        if os.path.exists(path):
            return path
    return None


def annotation_reason(lines, idx):
    # look upward from a method/class declaration for @Disabled/@Ignore and comments
    comments = []
    found = None
    j = idx - 1
    while j >= 0 and j >= idx - 8:
        s = lines[j].strip()
        m = re.match(r'@(Disabled|Ignore)\s*(\((.*)\))?', s)
        if m:
            found = "@%s%s" % (m.group(1), "(" + m.group(3) + ")" if m.group(3) else "")
        elif s.startswith("//") or s.startswith("*") or s.startswith("/*"):
            text = s.lstrip("/*").strip()
            if text:
                comments.insert(0, text)
        elif s.startswith("@") or s == "":
            pass
        else:
            break
        j -= 1
    if found:
        return found + (" -- " + " ".join(comments) if comments else "")
    return None


def read_lines(module, cls):
    path = find_source(module, cls)
    if not path:
        return None
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read().splitlines()


def class_reason(lines, cls):
    simple = cls.split(".")[-1].split("$")[-1]
    for i, line in enumerate(lines):
        if re.search(r'\bclass\s+' + re.escape(simple) + r'\b', line):
            r = annotation_reason(lines, i)
            if r:
                return "upstream class-level " + r
            break
    return None


def source_reason(module, cls, name):
    lines = read_lines(module, cls)
    if lines is None:
        return None
    meth = name.split("(")[0].split("[")[0]
    decl = None
    for i, line in enumerate(lines):
        if re.search(r'\b(void|[\w<>\[\]]+)\s+' + re.escape(meth) + r'\s*\(', line):
            decl = i
            break
    if decl is not None:
        r = annotation_reason(lines, decl)
        if r:
            return "upstream " + r
        # assumption inside the method body
        for k in range(decl, min(decl + 25, len(lines))):
            if re.search(r'assume\w*\(', lines[k]):
                return "upstream assumption not met: " + lines[k].strip()
    return class_reason(lines, cls)


def disabled_methods(lines):
    # (method, reason) for every @Disabled/@Ignore-annotated method in a source file
    out = []
    for i, line in enumerate(lines):
        m = re.search(r'\bvoid\s+(\w+)\s*\(', line)
        if m:
            r = annotation_reason(lines, i)
            if r:
                out.append((m.group(1), "upstream " + r))
    return out


TXT_RE = re.compile(r'Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+)')


def scan_txt(mod, tot, skipped):
    for f in sorted(glob.glob(os.path.join(mod, "target", "surefire-reports", "*.txt"))):
        cls = os.path.basename(f)[:-4]
        with open(f, encoding="utf-8", errors="replace") as fh:
            m = TXT_RE.search(fh.read())
        if not m:
            continue
        run, fail, err, skip = (int(x) for x in m.groups())
        tot[0] += run
        tot[1] += fail
        tot[2] += err
        tot[3] += skip
        if skip:
            lines = read_lines(mod, cls) or []
            creason = class_reason(lines, cls)
            meths = disabled_methods(lines)
            if creason:
                skipped.append((mod, cls, "(all %d tests)" % skip, creason))
            elif meths:
                for meth, reason in meths:
                    skipped.append((mod, cls, meth, reason))
            else:
                # surefire's txt report can file a skipped class-level @Disabled class
                # under a neighbouring class; list the module's @Disabled sites instead
                for scls, meth, reason in module_disabled_sites(mod):
                    skipped.append((mod, scls, meth, reason + " (txt report filed the skip under "
                                    + cls.split(".")[-1] + ")"))


def module_disabled_sites(mod):
    sites = []
    base = os.path.join(mod, "src", "test", "java")
    for path in sorted(glob.glob(os.path.join(base, "**", "*.java"), recursive=True)):
        cls = os.path.relpath(path, base)[:-5].replace(os.sep, ".")
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
        creason = class_reason(lines, cls)
        if creason:
            sites.append((cls, "", creason))
        for meth, reason in disabled_methods(lines):
            sites.append((cls, meth, reason))
    return sites


def scan_xml(files, mod, tot, skipped):
    seen = set()
    for f in files:
        root = ET.parse(f).getroot()
        for tc in root.iter("testcase"):
            key = (tc.get("classname"), tc.get("name"))
            tot[0] += 1
            if tc.find("failure") is not None:
                tot[1] += 1
            elif tc.find("error") is not None:
                tot[2] += 1
            s = tc.find("skipped")
            if s is not None:
                tot[3] += 1
                if key in seen:
                    continue
                seen.add(key)
                msg = (s.get("message") or "").strip()
                reason = source_reason(mod, key[0], key[1] or "") or (
                    "surefire: " + msg if msg else "no reason recorded")
                skipped.append((mod, key[0], key[1], reason))


def main(modules):
    grand = [0, 0, 0, 0]
    skipped = []
    print("=" * 72)
    print("SEAL TEST REPORT (surefire reports)")
    for mod in modules:
        tot = [0, 0, 0, 0]
        files = sorted(glob.glob(os.path.join(mod, "target", "surefire-reports", "TEST-*.xml")))
        if files:
            scan_xml(files, mod, tot, skipped)
        else:
            scan_txt(mod, tot, skipped)
        passed = tot[0] - tot[1] - tot[2] - tot[3]
        print("%-28s run=%d passed=%d failures=%d errors=%d skipped=%d"
              % (mod, tot[0], passed, tot[1], tot[2], tot[3]))
        grand = [a + b for a, b in zip(grand, tot)]
    print("Note: logback-classic and logback-classic-blackbox run surefire in two executions"
          " (default-test + singleJVM); a skip listed once may be counted in both executions.")
    print("SKIPPED TESTS (one line per test, reason from the upstream source):")
    for mod, cls, name, reason in skipped:
        short = cls.replace("ch.qos.logback.", "")
        print("  SKIP %s#%s: %s" % (short, name, reason))
    passed = grand[0] - grand[1] - grand[2] - grand[3]
    print("TOTAL: tests run=%d, passed=%d, failures=%d, errors=%d, skipped=%d"
          % (grand[0], passed, grand[1], grand[2], grand[3]))
    print("=" * 72)
    return 1 if grand[1] or grand[2] or grand[0] == 0 else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
