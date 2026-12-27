#!/bin/bash
# Check that the prediction kernel binaries a pull request ships are exactly what its source builds.
#
# Used by .github/workflows/kernel-binaries-check.yml. The cross-build is reproducible (same zig, same
# flags, no timestamps or build paths in the output), so a binary that is not byte-for-byte identical to
# a fresh build of the PR's own prediction_kernel.cpp did not come from that source, whoever committed it.
#
# Usage: kernel_binaries_match.sh <pr-commit> <changed-files-list> <build-script>
#   pr-commit           the PR head commit, already fetched into this repository
#   changed-files-list  a file listing the paths the PR changes, one per line
#   build-script        the build_kernel_cross.sh to build with: always main's copy, so a PR cannot change how it is checked
# Needs zig on PATH (or ZIG set) at the version kernel-binaries uses. Exits 0 when the PR changes none of
# the kernel's inputs or outputs, or when every binary matches; 1 when any binary is missing or differs.
set -euo pipefail

PR_COMMIT="$1"
CHANGED_FILES="$2"
BUILD_SCRIPT="$3"
BINARIES="x86_64 aarch64 armv7l i686 darwin_arm64 darwin_x86_64"

if ! grep -qE '^apps/predbat/(prediction_kernel\.cpp|build_kernel_cross\.sh|prediction_kernel_lib_[^/]+\.so)$' "$CHANGED_FILES"; then
    echo "This PR changes no prediction kernel source, build script or binary, so there is nothing to check."
    exit 0
fi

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
    echo "A PR that changes build_kernel_cross.sh itself cannot pass this check: ask a maintainer to take it into"
    echo "springfall2008/batpred, where the kernel-binaries job rebuilds the binaries instead."
fi
exit "$failed"
