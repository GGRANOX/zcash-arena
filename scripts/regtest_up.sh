#!/usr/bin/env bash
# Start a private Zcash regtest network with four separate zcashd nodes/wallets:
#   miner  (produces blocks, acts as faucet)    RPC 127.0.0.1:18262
#   arena  (the game host)                      RPC 127.0.0.1:18232
#   alice  (player 1)                           RPC 127.0.0.1:18242
#   bob    (player 2)                           RPC 127.0.0.1:18252
# All network upgrades up to NU6.1 are active from block 1, so Orchard works.
# Credentials below are for this throwaway local chain only.
set -euo pipefail
IMAGE=${ZCASHD_IMAGE:-electriccoinco/zcashd:v6.20.0}
ROOT=${ARENA_REGTEST_DIR:-$HOME/.zarena-regtest}
NET=zarena-net

docker network inspect $NET >/dev/null 2>&1 || docker network create $NET >/dev/null

start_node() {
  local name=$1 port=$2
  docker rm -f "zarena-$name" >/dev/null 2>&1 || true
  rm -rf "$ROOT/$name" && mkdir -p "$ROOT/$name"
  cat > "$ROOT/$name/zcash.conf" <<EOF
regtest=1
server=1
rpcuser=arena
rpcpassword=regtest-only
rpcallowip=0.0.0.0/0
rpcbind=0.0.0.0
rpcport=18232
listen=1
experimentalfeatures=1
i-am-aware-zcashd-will-be-replaced-by-zebrad-and-zallet-in-2025=1
nuparams=5ba81b19:1
nuparams=76b809bb:1
nuparams=2bb40e60:1
nuparams=f5b9230b:1
nuparams=e9ff75a6:1
nuparams=c2d6d0b4:1
nuparams=c8e71055:1
nuparams=4dec4df0:1
EOF
  for peer in miner arena alice bob; do
    [ "$peer" != "$name" ] && echo "addnode=zarena-$peer:18344" >> "$ROOT/$name/zcash.conf"
  done
  chown -R 2001:2001 "$ROOT/$name" 2>/dev/null || chmod -R a+rwX "$ROOT/$name"
  docker run -d --restart unless-stopped --name "zarena-$name" --network $NET -p "127.0.0.1:$port:18232" \
    -v "$ROOT/$name:/srv/zcashd/.zcash" --entrypoint zcashd "$IMAGE" -printtoconsole >/dev/null
}

start_node arena 18232
start_node alice 18242
start_node bob 18252
start_node miner 18262

cli() { docker exec "zarena-$1" zcash-cli "${@:2}"; }
for n in miner arena alice bob; do
  until cli $n getblockcount >/dev/null 2>&1; do sleep 1; done
done
echo "nodes up"
python3 "$(dirname "$0")/bootstrap.py"
