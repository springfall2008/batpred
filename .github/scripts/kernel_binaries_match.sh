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
# Which files the PR changes is worked out here from the two commits, never from a file list, which the GitHub
# API truncates. Needs zig on PATH (or ZIG set) at the version kernel-binaries uses. Exits 0 when the PR changes
# none of the kernel's inputs or outputs and adds no native library, or when every binary matches; 1 when the PR
# changes the build script, adds or changes any native library other than the six kernel binaries, or when any
# of the six is missing or differs.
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

# Any other native library the PR adds or changes is unverifiable here, and dangerous: prediction_kernel.py loads
# a local prediction_kernel_lib.so before the per-architecture binary, and Python imports an extension module
# (name.cpython-*.so, name.abi3.so) ahead of name.py. So a fork PR may add or change no native library but the six.
# Compiled Python counts too: a lone name.pyc is imported as name, and an unchecked-hash .pyc in __pycache__ replaces a
# module's code without being checked against its source.
# A file counts by its name (.so, .so.N, .dylib, .pyd, .dll, .pyc, in any case) or by its first bytes (ELF, Mach-O or a
# Windows MZ header), whatever it is called. Paths are read NUL-separated, so git never quotes an odd name.
is_native() {
    local path="$1" lower magic
    lower=$(printf '%s' "$path" | tr '[:upper:]' '[:lower:]')
    case "$lower" in
        *.so | *.so.[0-9]* | *.dylib | *.pyd | *.dll | *.pyc) return 0 ;;
    esac
    magic=$(git cat-file -p "$PR_COMMIT:$path" 2>/dev/null | head -c 4 | od -An -tx1 | tr -d ' \n')
    # ELF; Mach-O 64 and 32 bit, either byte order; fat (universal) Mach-O 32 and 64 bit, either byte order; Windows MZ
    case "$magic" in
        # cspell:disable-next-line
        7f454c46 | cffaedfe | cefaedfe | feedfacf | feedface | cafebabe | cafebabf | bebafeca | bfbafeca | 4d5a*) return 0 ;;
    esac
    return 1
}
# Read the diff into a file first: in a process substitution a failed git diff would go unseen and the guard
# would check nothing, so a diff that cannot be read fails the check instead
diff_list="$(mktemp)"
trap 'rm -f "$diff_list"' EXIT
if ! git diff -z --no-renames --diff-filter=d --name-only "$BASE_COMMIT" "$PR_COMMIT" > "$diff_list"; then
    echo "::error::Could not list the files the PR changes between $BASE_COMMIT and $PR_COMMIT"
    exit 1
fi
# Exact membership: a substring test against the space-joined list would let a path such as
# "apps/predbat/prediction_kernel_lib_x86_64.so apps/predbat/prediction_kernel_lib_aarch64.so" pass as a kernel file
is_kernel_file() {
    local known
    for known in $KERNEL_FILES; do
        [ "$1" = "$known" ] && return 0
    done
    return 1
}
others=()
while IFS= read -r -d '' path; do
    if is_kernel_file "$path"; then
        continue
    fi
    if is_native "$path"; then
        others+=("$path")
    fi
done < "$diff_list"
if [ "${#others[@]}" -gt 0 ]; then
    for path in "${others[@]}"; do
        printf '::error::%q is a native library this check cannot verify\n' "$path"
    done
    echo
    echo "A pull request from a fork may add or change no native library other than the six prediction kernel binaries,"
    echo "which this check rebuilds from source. Remove the files listed above."
    exit 1
fi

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
trap 'rm -rf "$WORK" "$diff_list"' EXIT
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
    echo "This check always builds with main's copy of apps/predbat/build_kernel_cross.sh. Merge the latest main from"
    echo "springfall2008/batpred (not your fork's main) into your branch first, so your copy is the same, then rebuild with"
    echo "it unchanged and zig $(${ZIG:-zig} version) on Linux x86-64, as CI does (on a Mac, in a Linux Docker container),"
    echo "and commit all six. A build on another host has not been shown to give the same bytes."
fi
exit "$failed"
