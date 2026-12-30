#!/usr/bin/env bash
set -euo pipefail

root=${1:?Pass the ArchiveBox Live directory}
registry=ghcr.io/archivebox/archivebox
runtime="$root/runtime"
artifacts="$root/artifacts"
mkdir -p "$runtime" "$artifacts"
exec 9>"$root/.image-update.lock"
flock -n 9 || exit 0

prune_images() {
	local active=$1 dir disk
	# A missing or corrupt launcher must never cause us to delete the last good disk.
	[[ "$active" =~ ^[0-9]+\.[0-9]+\.[0-9]+(rc[0-9]+)?(-[a-f0-9]{12})?$ ]] || return 0
	disk="$artifacts/$active/archivebox.erofs"
	[[ ! -L "$artifacts/$active" && ! -L "$disk" && -s "$disk" && -s "$artifacts/$active/archivebox-index.sqlite3.gz" ]] || return 0
	jq -e --arg version "$active" --argjson size "$(wc -c < "$disk")" \
		'.version == $version and .imageSize == $size and (.ranges | length > 0)' "$runtime/startup-ranges.json" >/dev/null || return 0

	# These are extracted guest files on a bind mount, outside Docker's image cleanup.
	for dir in "$artifacts"/*; do
		[[ -d "$dir" && ! -L "$dir" && "$dir" != "$artifacts/$active" ]] || continue
		[[ "${dir##*/}" =~ ^[0-9]+\.[0-9]+\.[0-9]+(rc[0-9]+)?(-[a-f0-9]{12})?$ ]] || continue
		[[ -f "$dir/archivebox.erofs" ]] || continue
		rm -f -- "$dir"/{archivebox.erofs,archivebox-index.sqlite3.gz,version.json,startup-ranges.json,setup.sh,http.js,kernel.js}
		rmdir --ignore-fail-on-non-empty -- "$dir"
	done
}

current=
if [[ -s "$runtime/startup-ranges.json" ]]; then
	current=$(jq -er .version "$runtime/startup-ranges.json")
fi
# Recover an interrupted handoff even if the registry is down or the tag hasn't changed.
prune_images "$current"
# The lock excludes a live download. A reboot can leave a partial docker cp behind.
for dir in "$root"/.image-update.??????; do
	[[ -d "$dir" && ! -L "$dir" ]] || continue
	rm -rf -- "$dir"
done

dev_digest() {
	docker buildx imagetools inspect "$registry:dev" --raw |
		jq -er '.manifests[] | select(.platform.os == "linux" and .platform.architecture == "arm64") | .digest'
}

digest=$(dev_digest)
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
source="archivebox/archivebox:dev@$digest"
# The first CI bundle replaces a manually built image even at the same app version.
if [[ "$current" == *"-${digest:7:12}" && -r "$artifacts/$current/version.json" ]] &&
	jq -e --arg source "$source" '.image == $source' "$artifacts/$current/version.json" >/dev/null; then
	exit 0
fi

bundle="ghcr.io/archivebox/archivebox-unkernel:live-${digest#sha256:}"
# It can take a few minutes for CI to publish the guest after promoting :dev.
if ! metadata=$(docker buildx imagetools inspect "$bundle" --raw 2>&1); then
	if [[ "$metadata" == *"not found"* ]]; then
		echo "Waiting for CI to publish the ArchiveBox Live image for $digest"
		exit 0
	fi
	echo "$metadata" >&2
	exit 1
fi

stage=$(mktemp -d "$root/.image-update.XXXXXX")
container=
pulled=
cleanup() {
	rm -rf -- "$stage"
	if [[ -n "$container" ]]; then
		docker rm "$container" >/dev/null
	fi
	if [[ -n "$pulled" ]]; then
		docker image rm "$bundle" >/dev/null
	fi
}
trap cleanup EXIT
# Pulling and unpacking the bundle temporarily keeps several copies of the disk.
available=$(df -B1 --output=avail "$root" | tail -n 1)
if (( available < 5 * 1024 ** 3 )); then
	echo 'Insufficient free space to stage the ArchiveBox Live image' >&2
	exit 1
fi
docker pull "$bundle"
pulled=1
container=$(docker create "$bundle" /bin/true)
docker cp "$container:/guest" "$stage/guest"

guest="$stage/guest"
jq -e --arg source "$source" '.image == $source' "$guest/version.json" >/dev/null
version=$(jq -er .version "$guest/version.json")
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(rc[0-9]+)?$ ]]
artifact="$version-${digest:7:12}"
plan="$guest/startup-ranges.json"
size=$(wc -c < "$guest/archivebox.erofs")
test -s "$guest/archivebox-index.sqlite3.gz"
jq -e --arg version "$artifact" --argjson imageSize "$size" \
	'.version == $version and .imageSize == $imageSize and (.ranges | length > 0)' "$plan" >/dev/null
if [[ -f "$guest/setup.sh" ]]; then
	install -m 644 "$guest/setup.sh" "$stage/setup.sh"
fi
# The download may have overlapped another promotion. Never activate an old digest.
[[ "$(dev_digest)" == "$digest" ]] || exit 0
if [[ ! -e "$artifacts/$artifact" ]]; then
	chmod 755 "$guest"
	mv "$guest" "$artifacts/$artifact"
	plan="$artifacts/$artifact/startup-ranges.json"
fi
install -m 644 "$plan" "$stage/startup-ranges.json"
# Publish immutable files before making fresh launcher loads select them.
if [[ -f "$stage/setup.sh" ]]; then
	mv -f "$stage/setup.sh" "$runtime/setup.sh"
fi
mv -f "$stage/startup-ranges.json" "$runtime/startup-ranges.json"
prune_images "$artifact"
echo "ArchiveBox Live now uses $source"
