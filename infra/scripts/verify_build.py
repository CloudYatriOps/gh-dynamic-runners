import io
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile

DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


class Rejected(Exception):
    pass


def check_run(run, repository, workflow_id):
    repo_of = lambda key: (run.get(key) or {}).get("full_name")
    if repo_of("repository") != repository or repo_of("head_repository") != repository:
        raise Rejected("run belongs to a different repository")
    if run.get("workflow_id") != workflow_id:
        raise Rejected("run is not the Build workflow of this repository")
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        raise Rejected("run did not complete successfully (status=%s, conclusion=%s)" % (run.get("status"), run.get("conclusion")))
    if run.get("event") not in ("push", "workflow_dispatch"):
        raise Rejected("run was triggered by %s; only push and manual runs publish images" % run.get("event"))
    sha = run.get("head_sha") or ""
    if not re.match(r"^[0-9a-f]{40}$", sha):
        raise Rejected("run has no valid commit")
    return sha


def check_manifest(manifest, repository, sha, run_id):
    lower = repository.lower()
    if manifest.get("schema") != 1:
        raise Rejected("unsupported manifest schema")
    if manifest.get("repository") != repository:
        raise Rejected("manifest repository does not match")
    if manifest.get("source_sha") != sha:
        raise Rejected("manifest commit does not match the run")
    if str(manifest.get("build_run_id")) != str(run_id):
        raise Rejected("manifest run id does not match")
    refs = {}
    for key, suffix in (("controller", "-controller"), ("runner", "-runner")):
        entry = manifest.get(key) or {}
        digest, image = entry.get("digest") or "", entry.get("image") or ""
        if not DIGEST.match(digest):
            raise Rejected("%s digest is not a sha256 digest" % key)
        prefix = "ghcr.io/" + lower + suffix + ":"
        if not image.startswith(prefix):
            raise Rejected("%s image is not in this repository's GHCR namespace" % key)
        refs[key] = image.split(":")[0] + "@" + digest
    return refs


class StripAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlparse(newurl).netloc != urllib.parse.urlparse(req.full_url).netloc:
            new.headers.pop("Authorization", None)
        return new


def fetch(url, token, binary=False):
    request = urllib.request.Request(url, headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json", "User-Agent": "deploy-verify"})
    opener = urllib.request.build_opener(StripAuthOnRedirect)
    try:
        data = opener.open(request, timeout=30).read()
    except urllib.error.HTTPError as exc:
        raise Rejected("GitHub returned HTTP %s for %s" % (exc.code, url.split("?")[0]))
    return data if binary else json.loads(data.decode("utf-8"))


def main():
    token, repository, run_id = os.environ["GITHUB_TOKEN"], os.environ["GITHUB_REPOSITORY"], os.environ["BUILD_RUN_ID"]
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    if not re.match(r"^[0-9]+$", run_id):
        raise Rejected("build_run_id must be a numeric workflow run ID")
    base = "%s/repos/%s" % (api, repository)
    run = fetch("%s/actions/runs/%s" % (base, run_id), token)
    workflow_id = fetch("%s/actions/workflows/build.yml" % base, token)["id"]
    sha = check_run(run, repository, workflow_id)
    artifacts = fetch("%s/actions/runs/%s/artifacts" % (base, run_id), token)["artifacts"]
    found = [a for a in artifacts if a["name"] == "build-manifest" and not a.get("expired")]
    if not found:
        raise Rejected("run %s has no build-manifest artifact; it did not publish images" % run_id)
    archive = zipfile.ZipFile(io.BytesIO(fetch(found[0]["archive_download_url"], token, binary=True)))
    manifest = json.loads(archive.read("build-manifest.json").decode("utf-8"))
    refs = check_manifest(manifest, repository, sha, run_id)
    lines = ["sha=%s" % sha, "controller=%s" % refs["controller"], "runner=%s" % refs["runner"]]
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a") as handle:
            handle.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    try:
        main()
    except Rejected as exc:
        print("::error::" + str(exc))
        sys.exit(1)
