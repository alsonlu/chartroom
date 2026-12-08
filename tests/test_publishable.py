import codecs
import os
import re
import subprocess
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PATHS = ["/hfref/"]
WORDS = ("crybgba barcrybgba crybgbaplpyr angbzn dhneel-zpc fqz.argjbex gerrubhfr pzf-pngnybt pbfzbf ohernh gnetrg-zrgevpf "
         "qngncher cbqvhz fjrrcre pbzzreprgbbyf xebabf fxvyyuho fubc-cyngsbez rpbzz zntvpung jneenagl-cyngsbez cnlzragf-cyngsbez "
         "rg-freivprf qrpx-cyngsbez fho-4134 pbagrkg-qbp-hcqngre qnvyl-fgnaqhc-cbfgre").split()
OWNER = ["nyfba", "nyfbayh"]
OWNER_REPO_URL = re.compile(r"https://github\.com/" + codecs.encode("nyfbayh", "rot13") + r"/[\w.-]+", re.I)


def decoded(words):
    return [codecs.encode(w, "rot13") for w in words]


def word_pattern(words):
    return re.compile(r"(?<![A-Za-z0-9_])(?:%s)(?![A-Za-z0-9_])" % "|".join(map(re.escape, decoded(words))), re.I)


def tracked_files():
    r = subprocess.run(["git", "-C", REPO, "ls-files", "-co", "--exclude-standard"], capture_output=True, text=True)
    if r.returncode == 0:
        return [f for f in r.stdout.splitlines() if os.path.isfile(os.path.join(REPO, f))]
    return [os.path.relpath(os.path.join(d, f), REPO) for d, dirs, files in os.walk(REPO) if ".git" not in d.split(os.sep) for f in files]


def hits(files, pattern, strip=None):
    out = []
    for f in files:
        with open(os.path.join(REPO, f), errors="replace") as fh:
            for n, line in enumerate(fh, 1):
                if pattern.search(strip.sub("", line) if strip else line):
                    out.append("%s:%d: %s" % (f, n, line.strip()[:120]))
    return out


class PublishableTree(unittest.TestCase):
    def setUp(self):
        self.files = tracked_files()

    def test_no_home_directory_path(self):
        pattern = re.compile("|".join(map(re.escape, decoded(PATHS))), re.I)
        self.assertEqual(hits(self.files, pattern), [])

    def test_no_employer_internal_host_or_personal_project(self):
        self.assertEqual(hits(self.files, word_pattern(WORDS)), [])

    def test_owner_named_only_in_license_and_owner_repo_links(self):
        others = [f for f in self.files if f != "LICENSE"]
        self.assertEqual(hits(others, word_pattern(OWNER), strip=OWNER_REPO_URL), [])

    def test_license_is_mit_and_names_the_owner(self):
        with open(os.path.join(REPO, "LICENSE")) as fh:
            text = fh.read()
        self.assertIn("MIT License", text)
        self.assertTrue(word_pattern(OWNER).search(text))

    def test_path_check_catches_a_planted_path(self):
        pattern = re.compile("|".join(map(re.escape, decoded(PATHS))), re.I)
        self.assertTrue(pattern.search("see %ssomeone/x" % codecs.encode("/HFREF/", "rot13")))


if __name__ == "__main__":
    unittest.main()
