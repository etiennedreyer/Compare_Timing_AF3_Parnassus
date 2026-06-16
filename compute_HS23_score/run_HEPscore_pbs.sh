#!/bin/bash
#PBS -N hepscore23_xeon5320
#PBS -q N
#PBS -l walltime=08:00:00
#PBS -l ncpus=26
#PBS -l mem=64gb
# Ask the scheduler for Xeon 5320 nodes.
# If the cluster resource name changes, remove this and rely on runtime guard.
#PBS -l cputype=xeon-5320
#PBS -l io=1
#PBS -o /storage/agrp/dreyet/f_delphes/TimeAF3/compute_HS23_score/logs/hepscore23.out
#PBS -e /storage/agrp/dreyet/f_delphes/TimeAF3/compute_HS23_score/logs/hepscore23.err

# CPU HEPScore23 batch driver.
# Example submit:
# qsub -v SITE=mycluster_xeon5320,NCORES=26,WORKDIR=/storage/agrp/dreyet/f_delphes/TimeAF3/compute_HS23_score/workdir run_HEPscore_pbs.sh

set -euo pipefail

# Some cluster startup scripts assume nounset is off.
set +u
source ~/.bashrc
set -u

if ! command -v conda >/dev/null 2>&1; then
  if [[ -f /usr/wipp/conda/24.5.0u/etc/profile.d/conda.sh ]]; then
    # Non-interactive PBS shells may not define conda; source it explicitly.
    source /usr/wipp/conda/24.5.0u/etc/profile.d/conda.sh
  fi
fi

if ! command -v conda >/dev/null 2>&1; then
  echo "conda is not available in batch environment; cannot activate 'apptainer' env"
  exit 1
fi

conda activate apptainer

TOP_DIR="/storage/agrp/dreyet/f_delphes/TimeAF3/compute_HS23_score"
cd "$TOP_DIR"
mkdir -p "$TOP_DIR/logs"

cpu_model="$(awk -F': ' '/^model name/ {print $2; exit}' /proc/cpuinfo || true)"
if [[ -z "$cpu_model" ]]; then
  cpu_model="unknown-cpu"
fi

TARGET_CPU_MODEL="${TARGET_CPU_MODEL:-Intel(R) Xeon(R) Gold 5320 CPU @ 2.20GHz}"
ENFORCE_CPU_MODEL="${ENFORCE_CPU_MODEL:-true}"

cpu_model_tag="$(echo "$cpu_model" | tr ' /()@' '_' | tr -cd '[:alnum:]_.' | sed 's/__*/_/g')"
CPU_INFO_FILE="${CPU_INFO_FILE:-$TOP_DIR/logs/cpu_model_${PBS_JOBID:-manual}.txt}"

{
  echo "job_id=${PBS_JOBID:-manual}"
  echo "host=${HOSTNAME:-$(hostname -s)}"
  echo "model_name=${cpu_model}"
  echo "nproc=$(nproc)"
  echo "timestamp=$(date -Iseconds)"
  lscpu
} > "$CPU_INFO_FILE"

if [[ "$ENFORCE_CPU_MODEL" == "true" && "$cpu_model" != "$TARGET_CPU_MODEL" ]]; then
  echo "[run_HEPscore_pbs] CPU mismatch: expected '$TARGET_CPU_MODEL' but got '$cpu_model'"
  echo "[run_HEPscore_pbs] Exiting early without running HEPScore."
  exit 2
fi

SITE="${SITE:-${HOSTNAME:-$(hostname -s)}_${cpu_model_tag}}"
NCORES="${NCORES:-${PBS_NCPUS:-$(nproc)}}"
WORKDIR="${WORKDIR:-$TOP_DIR/workdir}"
HEPSCORE_VERSION="${HEPSCORE_VERSION:-v2.0}"
SUITE_VERSION="${SUITE_VERSION:-latest}"
EXECUTOR="${EXECUTOR:-singularity}"
PLUGINS="${PLUGINS:-f,l,m,s,p}"

# Reduce quota pressure by running heavy container extraction on local scratch,
# then syncing artifacts back to WORKDIR at the end.
USE_LOCAL_SCRATCH="${USE_LOCAL_SCRATCH:-true}"
SCRATCH_BASE="${SCRATCH_BASE:-${PBS_JOBFS:-${TMPDIR:-/tmp}}}"
SCRATCH_ROOT="${SCRATCH_BASE}/hepscore_${PBS_JOBID:-manual}"
RUN_WORKDIR="$WORKDIR"

if [[ "$USE_LOCAL_SCRATCH" == "true" ]]; then
  RUN_WORKDIR="${SCRATCH_ROOT}/workdir"
  mkdir -p "$RUN_WORKDIR"
fi

APPTAINER_CACHE_DIR="${APPTAINER_CACHE_DIR:-${SCRATCH_ROOT}/apptainer_cache}"
APPTAINER_TEMP_DIR="${APPTAINER_TEMP_DIR:-${SCRATCH_ROOT}/apptainer_tmp}"
mkdir -p "$APPTAINER_CACHE_DIR" "$APPTAINER_TEMP_DIR"

export TMPDIR="$APPTAINER_TEMP_DIR"
export APPTAINER_CACHEDIR="$APPTAINER_CACHE_DIR"
export APPTAINER_TMPDIR="$APPTAINER_TEMP_DIR"
export SINGULARITY_CACHEDIR="$APPTAINER_CACHE_DIR"
export SINGULARITY_TMPDIR="$APPTAINER_TEMP_DIR"

sync_results_back() {
  if [[ "$RUN_WORKDIR" == "$WORKDIR" ]]; then
    return
  fi

  mkdir -p "$WORKDIR"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a "$RUN_WORKDIR/" "$WORKDIR/"
  else
    cp -a "$RUN_WORKDIR/." "$WORKDIR/"
  fi
}

trap sync_results_back EXIT

echo "[run_HEPscore_pbs] CPU model   : $cpu_model"
echo "[run_HEPscore_pbs] CPU info log: $CPU_INFO_FILE"
echo "[run_HEPscore_pbs] SITE tag    : $SITE"
echo "[run_HEPscore_pbs] Cores       : $NCORES"
echo "[run_HEPscore_pbs] Executor    : $EXECUTOR"
echo "[run_HEPscore_pbs] Workdir     : $WORKDIR"
echo "[run_HEPscore_pbs] Run workdir : $RUN_WORKDIR"
echo "[run_HEPscore_pbs] Scratch     : $SCRATCH_ROOT"
echo "[run_HEPscore_pbs] Cache dir   : $APPTAINER_CACHE_DIR"
echo "[run_HEPscore_pbs] Tmp dir     : $APPTAINER_TEMP_DIR"
echo "[run_HEPscore_pbs] HS version  : $HEPSCORE_VERSION"
echo "[run_HEPscore_pbs] Suite ver   : $SUITE_VERSION"

cmd=(
  bash ./run_HEPscore.sh
  --site "$SITE"
  --executor "$EXECUTOR"
  --workdir "$RUN_WORKDIR"
  --hepscore-version "$HEPSCORE_VERSION"
  --suite-version "$SUITE_VERSION"
  --ncores "$NCORES"
  --plugins "$PLUGINS"
)

if [[ "${INSTALL_ONLY:-false}" == "true" ]]; then
  cmd+=(--install-only)
fi

if [[ "${RUN_ONLY:-false}" == "true" ]]; then
  cmd+=(--run-only)
fi

echo "[run_HEPscore_pbs] Command: ${cmd[*]}"
"${cmd[@]}"
