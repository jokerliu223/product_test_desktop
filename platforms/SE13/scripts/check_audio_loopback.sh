#!/bin/sh
if [ "$(id -u)" -ne 0 ]; then
    printf 'linaro\n' | sudo -S -p '' sh "$0" "$@"
    exit $?
fi

# Audio Loopback Hardware Test - X2 Dummy Codec
#
# Approach: check if RX unique sample values exist in TX unique sample values
# Uses awk associative array for membership check (no comm/sort dependency)
# BusyBox awk compatible: no NR==FNR, no sort+comm lexical/numeric mismatch

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
WORKDIR=${SCRIPT_DIR}/audio_test/ref
TX=$WORKDIR/promise_16k_32bit_8ch_12s.wav
RX=$WORKDIR/test_v218.wav
TMP=/tmp/loopback_test

MEMBERSHIP_THRESH=0.90
TX_DATA_OFF=102
RX_DATA_OFF=44
REC_SEC=10

# Case selection: "case_a" (IIS2 TX -> IIS1 RX, 片内 mux) or "case_b" (IIS4 RX -> IIS3 TX, 片内直连)
CASE="${1:-case_b}"

case "$CASE" in
    case_a)
        PLAY_CARD=0
        PLAY_DEV=0
        CAP_CARD=0
        CAP_DEV=1
        ;;
    case_b)
        PLAY_CARD=1
        PLAY_DEV=0
        CAP_CARD=1
        CAP_DEV=1
        ;;
    *)
        echo "Usage: $0 [case_a|case_b]"
        echo "  case_a: IIS2 TX -> IIS1 RX (片内 audio_sys mux)"
        echo "  case_b: IIS4 RX -> IIS3 TX (片内直连, 默认)"
        exit 1
        ;;
esac

echo "=== Audio Loopback Hardware Test ==="
echo "Case: $CASE"
echo "TX: $TX"
echo "RX: $RX (record ${REC_SEC}s)"
echo "Playback: card ${PLAY_CARD} device ${PLAY_DEV}"
echo "Capture:  card ${CAP_CARD} device ${CAP_DEV}"
echo "Threshold: ${MEMBERSHIP_THRESH}"
echo ""

rm -f "$RX"
mkdir -p "$TMP"

START_TIME=$(date +%s)

# Step 1: Simultaneous playback + recording
echo "[1/4] Starting playback + recording..."
tinyplay "$TX" -D ${PLAY_CARD} -d ${PLAY_DEV} &
PLAY_PID=$!
sleep 1
tinycap "$RX" -D ${CAP_CARD} -d ${CAP_DEV} -r 16000 -c 2 -b 32 -T "$REC_SEC"
CAP_RET=$?
kill "$PLAY_PID" 2>/dev/null
wait "$PLAY_PID" 2>/dev/null

if [ "$CAP_RET" -ne 0 ]; then
    echo "FAIL: tinycap error (exit=$CAP_RET)"
    rm -rf "$TMP"
    exit 1
fi

# Step 2: File existence check
if [ ! -f "$RX" ]; then
    echo "FAIL: No RX file created"
    rm -rf "$TMP"
    exit 1
fi
RX_SIZE=$(stat -c '%s' "$RX")
if [ "$RX_SIZE" -lt 100 ]; then
    echo "FAIL: RX too small ($RX_SIZE bytes)"
    rm -rf "$TMP"
    exit 1
fi
echo "[2/4] RX file: $RX_SIZE bytes"

# Step 3: RX not all zeros (32bit samples now)
ZERO_PCT=$(od -A n -t d4 -j "$RX_DATA_OFF" "$RX" | \
    awk '{for(i=1;i<=NF;i++){if($i==0)z++;t++}}END{if(t>0)printf"%.1f",z/t*100;else print"100"}')
echo "[3/4] RX zero ratio: ${ZERO_PCT}%"
IS_FAIL=$(awk -v z="$ZERO_PCT" -v t=5 'BEGIN{print(z>=t)?1:0}')
if [ "$IS_FAIL" = "1" ]; then
    echo "FAIL: RX mostly zeros (${ZERO_PCT}%)"
    rm -rf "$TMP"
    exit 1
fi

# Step 4: Value-set membership check using awk associative array
echo "[4/4] Value-set membership check..."

# Build TX unique value set file using od -t d4
# Both TX and RX are 32bit PCM, direct comparison
od -A n -t d4 -j "$TX_DATA_OFF" "$TX" | \
    awk '{for(i=1;i<=NF;i++)tx[$i]=1}END{for(k in tx)print k}' \
    > "$TMP/tx_set.txt"

TX_UNIQUE=$(wc -l < "$TMP/tx_set.txt")

# Load TX set into awk array via getline, then check each RX sample value
# RX is also 32bit PCM, use od -t d4
RESULT=$(od -A n -t d4 -j "$RX_DATA_OFF" "$RX" | \
    awk -v tfile="$TMP/tx_set.txt" '
    BEGIN { while((getline v < tfile) > 0) tx[v]=1; close(tfile) }
    { for(i=1;i<=NF;i++) { total++; if($i in tx) found++ } }
    END { printf "%d %d %.3f", found+0, total+0, found/total }
    ')

FOUND=$(echo "$RESULT" | awk '{print $1}')
TOTAL=$(echo "$RESULT" | awk '{print $2}')
RATIO=$(echo "$RESULT" | awk '{print $3}')
NOT_FOUND=$(awk -v f="$FOUND" -v t="$TOTAL" 'BEGIN{print t-f}')

echo "  TX unique values (32bit): $TX_UNIQUE"
echo "  RX total samples checked: $TOTAL"
echo "  RX samples found in TX: $FOUND"
echo "  RX samples NOT in TX: $NOT_FOUND"
echo "  Membership ratio: $RATIO"

rm -rf "$TMP"

ELAPSED=$(awk -v s="$START_TIME" -v e="$(date +%s)" 'BEGIN{printf "%.1f",e-s}')

echo ""
IS_PASS=$(awk -v r="$RATIO" -v t="$MEMBERSHIP_THRESH" 'BEGIN{print(r>=t)?1:0}')
if [ "$IS_PASS" = "1" ]; then
    echo "=== HARDWARE OK ==="
    echo "Total time: ${ELAPSED}s"
    exit 0
else
    echo "=== HARDWARE FAIL ==="
    echo "Total time: ${ELAPSED}s"
    exit 1
fi