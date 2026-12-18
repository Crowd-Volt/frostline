#!/usr/bin/env bash
# azure-image.sh: Frostline ready at boot, as an image in your own Azure subscription.
#
#   azure-image.sh bake --group RG --gallery NAME [options]   a VM installs Frostline (its own anonymous download of Apple's
#                                                             runtime), builds the shared cache, and becomes a gallery image
#   azure-image.sh bake --group RG --gallery NAME --from VM   the same from a VM you installed yourself (your apps added):
#                                                             the cache wait, the quiet disk, the image; the VM is kept
#   azure-image.sh vm   --group RG --image VERSION_ID --name VM [options]   a new VM from that image, ready to run devices
#   azure-image.sh run  --group RG --name VM -- COMMAND...    run COMMAND as the Frostline account on that VM
#
# Everything goes through `az vm run-command`: the VMs need no public IP and no open port. The image holds Apple's iOS runtime,
# downloaded by that VM from Apple under Apple's terms: keep it in your own subscription (docs/ci.md, "Your own image").
set -euo pipefail

die() { echo "azure-image: $*" >&2; exit 2; }
say() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
since() { echo $(( $(date +%s) - $1 )); }

usage() { sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-2}"; }

cmd=${1:-}; [ -n "$cmd" ] || usage
shift
GROUP='' GALLERY='' LOCATION='' SIZE=Standard_D8ps_v6 SUBNET='' DEFINITION=frostline-ready VERSION='' TAGS=() KEEP_VM=0 FROM=''
IMAGE='' NAME='' ACCOUNT=ci DISK_SKU=Premium_LRS SSH_KEY='' RUN=()
while [ $# -gt 0 ]; do
  case $1 in
    --group) GROUP=$2; shift ;;
    --gallery) GALLERY=$2; shift ;;
    --location) LOCATION=$2; shift ;;
    --size) SIZE=$2; shift ;;
    --subnet) SUBNET=$2; shift ;;          # an existing subnet ID with outbound internet; else the VM gets a public IP, no inbound rule
    --definition) DEFINITION=$2; shift ;;
    --version) VERSION=$2; shift ;;
    --tag) TAGS+=("$2"); shift ;;          # KEY=VALUE, on every resource this script makes; repeat it
    --keep-vm) KEEP_VM=1 ;;
    --from) FROM=$2; KEEP_VM=1; shift ;;
    --image) IMAGE=$2; shift ;;
    --name) NAME=$2; shift ;;
    --account) ACCOUNT=$2; shift ;;
    --disk-sku) DISK_SKU=$2; shift ;;
    --ssh-key) SSH_KEY=$2; shift ;;        # a public key file for the VM's account; without it az generates one
    --) shift; RUN=("$@"); break ;;
    -h|--help) usage 0 ;;
    *) die "unknown option $1" ;;
  esac
  shift
done
[ -n "$GROUP" ] || die "--group is required"
command -v az > /dev/null || die "needs the Azure CLI (az), signed in to your subscription"
[[ $ACCOUNT =~ ^[a-z][a-z0-9_-]{0,30}$ ]] || die "--account must be a plain lower-case account name"
# the location: given, else the subnet's network's (a VM must sit in its subnet's region), else the group's
if [ -z "$LOCATION" ] && [ -n "$SUBNET" ]; then LOCATION=$(az network vnet show --ids "${SUBNET%/subnets/*}" --query location -o tsv); fi
[ -n "$LOCATION" ] || LOCATION=$(az group show -n "$GROUP" --query location -o tsv)

# no inbound port either way: run-command reaches the VM through Azure's agent
args() {   # fills NET, KEY and TAG for az vm create
  if [ -n "$SUBNET" ]; then NET=(--subnet "$SUBNET" --public-ip-address '' --nsg ''); else NET=(--nsg-rule NONE); fi
  if [ -n "$SSH_KEY" ]; then KEY=(--ssh-key-values "$SSH_KEY"); else KEY=(--generate-ssh-keys); fi
  TAG=(); [ ${#TAGS[@]} -eq 0 ] || TAG=(--tags "${TAGS[@]}")
}
NET=() KEY=() TAG=()
args

# as_account VM SCRIPT: run SCRIPT as the Frostline account in a login shell with its systemd user session; prints its output.
# run-command returns only the last 4 KB of output, so SCRIPT keeps its own output short. It runs its scripts with
# dash, which reads none of bash's quoting, so SCRIPT travels as base64 to a file that bash then runs.
as_account() {
  local vm=$1 body=$2 inner
  inner="set -euo pipefail
export XDG_RUNTIME_DIR=/run/user/\$(id -u) DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/\$(id -u)/bus
$body"
  az vm run-command invoke -g "$GROUP" -n "$vm" --command-id RunShellScript \
    --scripts "f=\$(mktemp); echo $(base64 -w0 <<< "$inner") | base64 -d > \$f; chmod 644 \$f
runuser -l $ACCOUNT -c \"bash \$f\"; echo rc=\$?; rm -f \$f" \
    --query 'value[0].message' -o tsv
}

ok_rc() { grep -q '^rc=0$' <<< "$1"; }

bake() {
  [ -n "$GALLERY" ] || die "bake needs --gallery NAME (made if missing)"
  local vm=${FROM:-${NAME:-frostline-bake-$(date -u +%Y%m%d%H%M)}} t0 t out disk snap ver
  VERSION=${VERSION:-$(date -u +%Y.%m%d.%H%M)}
  t0=$(date +%s)
  if [ -n "$FROM" ]; then
    LOCATION=$(az vm show -g "$GROUP" -n "$vm" --query location -o tsv)   # the snapshot and gallery sit with the VM
  else
    say "VM $vm ($SIZE) in $GROUP, $LOCATION"
    t=$(date +%s)
    az vm create -g "$GROUP" -n "$vm" -l "$LOCATION" --size "$SIZE" --image Canonical:ubuntu-24_04-lts:server-arm64:latest \
      --security-type Standard --admin-username "$ACCOUNT" "${KEY[@]}" "${NET[@]}" --os-disk-size-gb 128 \
      --storage-sku "$DISK_SKU" --os-disk-delete-option Delete --nic-delete-option Delete "${TAG[@]}" -o none
    say "VM up: $(since "$t") s"

    t=$(date +%s)
    out=$(as_account "$vm" 'curl -fsSL https://frostline.sh | bash > ~/frostline-install.log 2>&1; tail -5 ~/frostline-install.log')
    echo "$out" >&2; ok_rc "$out" || die "the install failed on $vm (its log: ~$ACCOUNT/frostline-install.log); the VM is kept"
    say "installed: $(since "$t") s"
  fi

  t=$(date +%s)
  out=$(as_account "$vm" 'frostline wait --for cache-ready --timeout 1800 > /dev/null && echo cache-ready')
  ok_rc "$out" || die "the shared cache did not get ready on $vm; the VM is kept"
  say "shared cache ready: $(since "$t") s"

  # nothing running and the disk quiet before the snapshot: no device, no background job, every block written
  out=$(as_account "$vm" 'frostline down --all --wait > /dev/null
    for i in $(seq 1 60); do s=$(frostline status 2>/dev/null || true); grep -q "\"running\": *true" <<< "$s" || break; sleep 5; done
    sudo sync; sudo fstrim -a > /dev/null; echo quiet')
  ok_rc "$out" || die "could not quiesce $vm; the VM is kept"

  t=$(date +%s)
  az vm deallocate -g "$GROUP" -n "$vm" -o none
  disk=$(az vm show -g "$GROUP" -n "$vm" --query storageProfile.osDisk.managedDisk.id -o tsv)
  snap=$(az snapshot create -g "$GROUP" -n "$vm-snap" -l "$LOCATION" --source "$disk" --incremental true \
    "${TAG[@]}" --query id -o tsv)
  say "deallocated and snapshotted: $(since "$t") s"

  t=$(date +%s)
  az sig show -g "$GROUP" -r "$GALLERY" -o none 2> /dev/null ||
    az sig create -g "$GROUP" -r "$GALLERY" -l "$LOCATION" "${TAG[@]}" -o none
  az sig image-definition show -g "$GROUP" -r "$GALLERY" -i "$DEFINITION" -o none 2> /dev/null ||
    az sig image-definition create -g "$GROUP" -r "$GALLERY" -i "$DEFINITION" -l "$LOCATION" --publisher private \
      --offer frostline --sku "$DEFINITION" --os-type Linux --os-state Specialized --hyper-v-generation V2 \
      --architecture Arm64 --features SecurityType=Standard "${TAG[@]}" -o none
  ver=$(az sig image-version create -g "$GROUP" -r "$GALLERY" -i "$DEFINITION" -e "$VERSION" -l "$LOCATION" \
    --os-snapshot "$snap" --replica-count 1 --storage-account-type "$DISK_SKU" "${TAG[@]}" --query id -o tsv)
  say "image version $VERSION: $(since "$t") s"

  az snapshot delete -g "$GROUP" -n "$vm-snap" -o none
  if [ "$KEEP_VM" = 1 ]; then say "kept $vm (deallocated)"; else az vm delete -g "$GROUP" -n "$vm" --yes -o none; say "deleted $vm"; fi
  say "done in $(since "$t0") s"
  echo "$ver"
}

vm() {
  [ -n "$IMAGE" ] && [ -n "$NAME" ] || die "vm needs --image VERSION_ID and --name VM"
  local t
  t=$(date +%s)
  # a specialized image keeps the baked VM's account, its Frostline state and its keys; az still asks for a key it does not use
  az vm create -g "$GROUP" -n "$NAME" -l "$LOCATION" --size "$SIZE" --image "$IMAGE" --specialized --security-type Standard \
    --admin-username "$ACCOUNT" "${KEY[@]}" "${NET[@]}" --storage-sku "$DISK_SKU" --os-disk-delete-option Delete \
    --nic-delete-option Delete "${TAG[@]}" -o none
  say "VM $NAME up: $(since "$t") s"
}

run() {
  [ -n "$NAME" ] && [ ${#RUN[@]} -gt 0 ] || die "run needs --name VM -- COMMAND..."
  local out
  out=$(as_account "$NAME" "$(printf '%q ' "${RUN[@]}")")
  echo "$out"; ok_rc "$out"
}

case $cmd in
  bake) bake ;;
  vm) vm ;;
  run) run ;;
  -h|--help) usage 0 ;;
  *) die "unknown command $cmd (bake, vm or run)" ;;
esac
