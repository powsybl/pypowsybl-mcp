# Preparation of a release for a Python powsybl-related project

## Prerequisites

Please refer to https://github.com/powsybl/.github/blob/main/BRANCHING_RELEASE_STRATEGY.md for general information 
regarding the powsybl projects.

You have to:
- have a **PGP/GPG key to sign your release**; the complete documentation is available [here](https://central.sonatype.org/pages/working-with-pgp-signatures.html)
  - If you are behind a proxy, you may encounter problems to publish your key. In that case, add `--keyserver-options "http-proxy=$http_proxy"` to your `gpg --send-keys` command: `gpg --keyserver keyserver.ubuntu.com --keyserver-options "http-proxy=$http_proxy" --send-keys <public_key> `

- **configure PyPI Trusted Publishing**
    - for a new PyPI project: https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc
    - for an existing PyPI project: https://docs.pypi.org/trusted-publishers/adding-a-publisher


## Step 1 : version management

The main branch is supposed to be in version X.Y.0.devK

### Creation of a release branch
```
# from main branch
git branch chore/prepare-release
git switch chore/prepare-release

# bump version to X.Y.0 from X.Y.0.devK
uv version --bump stable

# commit & push version to release branch
git commit -s -a -S -m "Bump to v$(uv version --short)"

# Add a commit for your next snapshot version (X.Y+1.0.dev0)
uv version --bump minor --bump dev=0
git commit -s -a -S -m "Bump to v$(uv version --short)"
git push -u origin chore/prepare-release

```

**MANUAL ACTION**

**Prepare a PR for chore/prepare-release into main** with this message:

```
> [!WARNING]
> **DO NOT** squash the commits, merge with fast-forward locally

<br/>

**Please check if the PR fulfills these requirements**
<!-- please use `'[x]'` to check the checkboxes, or submit the PR and then click the checkboxes -->
- [X] The commit message follows our guidelines


**What kind of change does this PR introduce?**
<!-- Bug fix, feature, docs update, ... -->
Prepare release vX.Y.0

**Other information**:
:warning: **DO NOT** squash the commits, merge with fast-forward locally

```
Wait until all the CI criteria are fully validated.


## Step 2: Merge of release branch

**MANUAL ACTION**

**Tag another maintainer as a reviewer to your pull request** so they can approve it.

Once it is approved, locally merge it by following these steps:

```
git checkout main
git pull
# use fast-forward merge (no merge commit)
git merge --ff chore/prepare-release
git push
```

## Step 3: tag version

```
git switch --detach main~1  # the "Bump to vX.Y.0" commit
# Create tag and push it
VERSION=$(uv version --short)
git switch - # back to main
# Create a signed tag on the commit immediately before HEAD (the one with vX.Y.0)
git tag -s "v${VERSION}" -m "Release v$VERSION" HEAD^
# Push the tag to origin
git push origin "v${VERSION}"
```

## Step 4: release note

Create a new release on GitHub:
- selection of the tag previously created (ex. vX.Y.0)
- release title: vX.Y.0
- complete the release notes
- publish release

## Step 5: package publication

If the CI has been correctly configured and pypi as well, the package will be automatically published after the 
creation of the release on GitHub.

Then you can check the published package using the installation guidelines of your project.
