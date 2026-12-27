#!/bin/bash
# Check that the prediction kernel binaries a pull request ships are exactly what its source builds.
#
# Used by .github/workflows/kernel-binaries-check.yml. The cross-build is reproducible (same zig, same
# flags, no timestamps or build paths in the output), so a binary that is not byte-for-byte identical to
# a fresh build of the PR's own prediction_kernel.cpp did not come from that source, whoever committed it.
#
# Usage: kernel_binaries_match.sh <pr-commit> <base-commit> <build-script>
#   pr-commit     the PR head commit, already fetched into this repository
#   base-commit   the commit the PR branched from (its merge base with main), already fetched
#   build-script  the build_kernel_cross.sh to build with: always main's copy, so a PR cannot change how it is checked
# Which kernel files the PR changes is worked out here from the two commits, never from a file list, which the
# GitHub API truncates. Needs zig on PATH (or ZIG set) at the version kernel-binaries uses. Exits 0 when the PR
# changes none of the kernel's inputs or outputs, or when every binary matches; 1 when the PR changes the build
# script, or when any binary is missing or differs.
set -euo pipefail

PR_COMMIT="$1"
BASE_COMMIT="$2"
BUILD_SCRIPT="$3"
BINARIES="x86_64 aarch64 armv7l i686 darwin_arm64 darwin_x86_64"
KERNEL_FILES="apps/predbat/prediction_kernel.cpp apps/predbat/build_kernel_cross.sh"
for arch in $BINARIES; do
    KERNEL_FILES="$KERNEL_FILES apps/predbat/prediction_kernel_lib_$arch.so"
done

# The object a path names in a commit, or "missing"
blob() {
    git rev-parse --verify --quiet "$1:$2" || echo missing
}

changed=""
for path in $KERNEL_FILES; do
    if [ "$(blob "$PR_COMMIT" "$path")" != "$(blob "$BASE_COMMIT" "$path")" ]; then
        changed="$changed $path"
    fi
done

if [ -z "$changed" ]; then
    echo "This PR changes no prediction kernel source, build script or binary, so there is nothing to check."
    exit 0
fi
echo "The PR changes:$changed"

case " $changed " in
    *" apps/predbat/build_kernel_cross.sh "*)
        # This check builds with main's script, so it cannot validate a change to the script itself
        echo "::error file=apps/predbat/build_kernel_cross.sh::This PR changes build_kernel_cross.sh, which this check cannot verify"
        echo
        echo "This check always builds with main's copy of build_kernel_cross.sh, so it cannot check binaries built with a"
        echo "changed one. Ask a maintainer to take this PR into springfall2008/batpred, where the kernel-binaries job"
        echo "rebuilds the binaries with the PR's own script."
        exit 1
        ;;
esac

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/apps/predbat"
git show "$PR_COMMIT:apps/predbat/prediction_kernel.cpp" > "$WORK/apps/predbat/prediction_kernel.cpp"
cp "$BUILD_SCRIPT" "$WORK/apps/predbat/build_kernel_cross.sh"
echo "Rebuilding the kernel binaries from the PR's prediction_kernel.cpp ($PR_COMMIT)"
bash "$WORK/apps/predbat/build_kernel_cross.sh"

failed=0
for arch in $BINARIES; do
    name="prediction_kernel_lib_$arch.so"
    if ! git cat-file -e "$PR_COMMIT:apps/predbat/$name" 2>/dev/null; then
        echo "::error file=apps/predbat/$name::$name is missing from the PR"
        failed=1
    elif git show "$PR_COMMIT:apps/predbat/$name" | cmp -s - "$WORK/apps/predbat/$name"; then
        echo "$name matches a rebuild from source"
    else
        echo "::error file=apps/predbat/$name::$name is not what the PR's prediction_kernel.cpp builds to"
        failed=1
    fi
done

if [ "$failed" -ne 0 ]; then
    echo
    echo "The committed kernel binaries do not match a rebuild of this PR's prediction_kernel.cpp."
    echo "This check always builds with main's copy of apps/predbat/build_kernel_cross.sh. Merge origin/main into your branch"
    echo "first, so your copy is the same, then rebuild with it unchanged and zig $(${ZIG:-zig} version), and commit all six."
fi
exit "$failed"
