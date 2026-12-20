"""Publish an existing stable tag from main. Do not edit releases or create tags."""
import json
import os
import re
import subprocess


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def version(tag):
    part = r"(0|[1-9][0-9]*)"
    match = re.fullmatch("v" + r"\.".join([part] * 3), tag)
    return tuple(map(int, match.groups())) if match else None


def main():
    tag = os.environ["RELEASE_TAG"]
    current = version(tag)
    if not current:
        if os.environ.get("PUSH_SHA"):
            print("Skipping non-stable tag")
            return
        raise SystemExit("Expected vMAJOR.MINOR.PATCH")
    ref = "refs/tags/" + tag
    commit = output("git", "rev-parse", "--verify", ref + "^{commit}")
    pushed = os.environ.get("PUSH_SHA")
    if pushed and pushed not in (commit, output("git", "rev-parse", ref)):
        raise SystemExit("Pushed tag changed")
    subprocess.run(["git", "merge-base", "--is-ancestor", commit, "HEAD"], check=True)

    repo = os.environ["GITHUB_REPOSITORY"]
    pages = json.loads(output("gh", "api", "--paginate", "--slurp",
                              f"repos/{repo}/releases?per_page=100"))
    stable = []
    for page in pages:
        for release in page:
            name = release["tag_name"]
            if name == tag:
                print("Release or draft already exists", tag)
                return
            if not release["draft"] and not release["prerelease"] and version(name):
                stable.append((version(name), name))
    args = ["gh", "release", "create", tag, "--repo", repo, "--verify-tag",
            "--title", "Nestra " + tag, "--generate-notes"]
    previous = [entry for entry in stable if entry[0] < current]
    if previous:
        args.extend(["--notes-start-tag", max(previous)[1]])
    if any(v > current for v, _ in stable):
        args.append("--latest=false")
    subprocess.run(args, check=True)


if __name__ == "__main__":
    main()
