#!/usr/bin/env bash
# ============================================================================
# Redmi Pulse On-Phone Helper (No PC required — Termux + Shizuku rish)
#
# Adapts automatically to your phone's real hardware & Android/OEM build:
#   - Detects supported display refresh rates (60 / 90 / 120 / 144 Hz)
#   - Detects HyperOS/MIUI vs standard AOSP refresh & speed controls
#   - Detects total RAM so low-RAM phones get swap relief without crippling 8+ GB phones
#   - Discovers your phone's actual launcher, dialer, SMS, and keyboard apps
#
# Safety rules:
#   - NEVER uninstalls any app (no pm uninstall).
#   - NEVER clears app data (no pm clear), wipes, or reboots.
#   - Saves every original value in ~/.redmi-pulse-phone/undo.env before editing.
#
# Usage:
#   bash redmi_pulse_on_phone.sh          # interactive menu
#   bash redmi_pulse_on_phone.sh scan     # read-only check-up
#   bash redmi_pulse_on_phone.sh boost    # guided reversible speed boost
#   bash redmi_pulse_on_phone.sh compile  # ART compile core apps or chosen app
#   bash redmi_pulse_on_phone.sh restrict # restrict background work on chosen app
#   bash redmi_pulse_on_phone.sh swap     # measure live zRAM swap thrashing (GiB/h)
#   bash redmi_pulse_on_phone.sh undo     # restore saved previous values
# ============================================================================

set -u

STATE_DIR="${HOME:-/data/local/tmp}/.redmi-pulse-phone"
UNDO_FILE="$STATE_DIR/undo.env"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RISH_BIN=""
if [[ "$(id -u 2>/dev/null || echo 99999)" -eq 2000 || "$(id -u 2>/dev/null || echo 99999)" -eq 0 ]]; then
  SHELL_MODE="direct"
elif command -v rish >/dev/null 2>&1; then
  SHELL_MODE="rish"
  RISH_BIN="$(command -v rish)"
elif [[ -x "$SCRIPT_DIR/rish" ]]; then
  SHELL_MODE="rish"
  RISH_BIN="$SCRIPT_DIR/rish"
else
  SHELL_MODE="missing"
fi

run_sh() {
  local cmd="$1"
  if [[ "$SHELL_MODE" == "direct" ]]; then
    sh -c "$cmd"
  elif [[ "$SHELL_MODE" == "rish" ]]; then
    "$RISH_BIN" -c "$cmd"
  else
    echo "Shizuku 'rish' was not found."
    echo "1. Install Shizuku and start it via Wireless Debugging."
    echo "2. In Shizuku -> 'Use Shizuku in terminal apps', export 'rish' + 'rish_shizuku.dex' to this folder or Termux PATH."
    echo "3. Re-run: bash $0"
    echo ""
    echo "Tip: You can also use the full Python app on your phone without Shizuku via"
    echo "Termux + Wireless Debugging ('pkg install python android-tools'). See README.md."
    return 1
  fi
}

require_shell() {
  if [[ "$SHELL_MODE" == "missing" ]]; then
    run_sh "true"
    exit 1
  fi
  if ! run_sh "id" >/dev/null 2>&1; then
    echo "Shizuku is not running or has not authorized this terminal."
    echo "Open Shizuku, start the service, and approve Termux when prompted."
    exit 1
  fi
}

save_original() {
  local var_name="$1" value="$2"
  mkdir -p "$STATE_DIR"
  chmod 700 "$STATE_DIR" 2>/dev/null || true
  touch "$UNDO_FILE"
  if ! grep -q "^${var_name}=" "$UNDO_FILE" 2>/dev/null; then
    printf '%s=%q\n' "$var_name" "$value" >> "$UNDO_FILE"
  fi
}

ask_yes_no() {
  local prompt="$1" reply=""
  read -r -p "$prompt [y/N]: " reply || return 1
  case "$reply" in
    y|Y|yes|YES) return 0 ;;
    *) return 1 ;;
  esac
}

detect_supported_rates() {
  run_sh 'dumpsys display 2>/dev/null' | tr -d '\r' | awk '
    /supportedRefreshRates/ {
      s=$0; sub(/.*supportedRefreshRates *\[/, "", s); sub(/\].*/, "", s);
      n=split(s, a, /[, ]+/);
      for(i=1;i<=n;i++) if(a[i]+0 >= 30 && a[i]+0 <= 240) printf "%d\n", int(a[i]+0.5);
    }
    /fps=/ {
      s=$0;
      while(match(s, /fps=[0-9]+(\.[0-9]+)?/)) {
        val=substr(s, RSTART+4, RLENGTH-4)+0;
        if(val >= 30 && val <= 240) printf "%d\n", int(val+0.5);
        s=substr(s, RSTART+RLENGTH);
      }
    }
  ' | sort -nu
}

detect_core_packages() {
  run_sh '
    home_pkg=$(cmd package resolve-activity --brief -c android.intent.category.HOME -a android.intent.action.MAIN 2>/dev/null | tr -d "\r" | grep "/" | head -n1 | cut -d/ -f1)
    dialer_pkg=$(cmd role get-role-holders android.app.role.DIALER 2>/dev/null | tr -d "\r" | grep -oE "[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)+" | head -n1)
    sms_pkg=$(cmd role get-role-holders android.app.role.SMS 2>/dev/null | tr -d "\r" | grep -oE "[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)+" | head -n1)
    ime_pkg=$(settings get secure default_input_method 2>/dev/null | tr -d "\r" | cut -d/ -f1)
    for p in "$home_pkg" "$dialer_pkg" "$sms_pkg" "$ime_pkg" com.android.systemui com.android.settings com.android.phone com.google.android.gms com.google.android.webview com.android.vending; do
      if [ -n "$p" ] && pm path "$p" >/dev/null 2>&1; then
        echo "$p"
      fi
    done
  ' | tr -d '\r' | awk '!seen[$0]++'
}

pick_launchable_package() {
  local all_pkgs filtered choice idx
  all_pkgs="$(run_sh 'cmd package query-activities --brief --user 0 -a android.intent.action.MAIN -c android.intent.category.LAUNCHER 2>/dev/null' | tr -d '\r' | grep '/' | cut -d/ -f1 | awk '!seen[$0]++')"
  if [[ -z "$all_pkgs" ]]; then
    echo "Could not list launchable apps." >&2
    return 1
  fi
  filtered="$all_pkgs"
  while true; do
    idx=1
    while IFS= read -r line; do
      printf '  %3d  %s\n' "$idx" "$line"
      idx=$((idx + 1))
    done <<< "$filtered"
    read -r -p "Enter app number (or type a search word like 'whats', 'all' to reset, 'q' to cancel): " choice || return 1
    case "$choice" in
      q|Q|"") return 1 ;;
      all|ALL) filtered="$all_pkgs"; continue ;;
    esac
    if [[ "$choice" =~ ^[0-9]+$ ]]; then
      local picked
      picked="$(printf '%s\n' "$filtered" | sed -n "${choice}p")"
      if [[ -n "$picked" ]]; then
        printf '%s' "$picked"
        return 0
      fi
      echo "Number out of range."
    else
      local sub
      sub="$(printf '%s\n' "$all_pkgs" | grep -i -F "$choice" || true)"
      if [[ -n "$sub" ]]; then
        filtered="$sub"
      else
        echo "No apps matched '$choice'. Try another keyword or 'all'."
      fi
    fi
  done
}

scan_phone() {
  require_shell
  echo "============================================"
  echo "  REDMI PULSE — Read-only Phone Check-up"
  echo "============================================"
  local rates_str
  rates_str="$(detect_supported_rates | tr '\n' ' ' | sed 's/ *$//')"
  run_sh '
    echo "Model:   $(getprop ro.product.model) ($(getprop ro.product.manufacturer), Android $(getprop ro.build.version.release))"
    echo "Build:   $(getprop ro.build.fingerprint)"
    echo ""
    echo "-- Memory & Swap --"
    grep -E "MemTotal|MemAvailable|SwapTotal|SwapFree" /proc/meminfo
    echo ""
    echo "-- Storage (/data) --"
    df -h /data | tail -n 1
    echo ""
    echo "-- Thermal (Framework vs Live HAL) --"
    dumpsys thermalservice 2>/dev/null | grep -m1 "Thermal Status:" || echo "Thermal Status: Unknown"
    dumpsys thermalservice 2>/dev/null | awk "/Current temperatures from HAL:/{f=1;next}/Current cooling/{f=0}f" | grep -E "SKIN|CPU|BATTERY" | head -n 5
    echo ""
    echo "-- Display & Animations --"
    echo "Animation scales (global): $(settings get global window_animation_scale) / $(settings get global transition_animation_scale) / $(settings get global animator_duration_scale)"
    echo "Window blurs disabled (1=off): $(settings get global disable_window_blurs)"
    echo "System min/peak refresh: $(settings get system min_refresh_rate) / $(settings get system peak_refresh_rate)"
    miui_hz=$(settings get secure miui_refresh_rate)
    [ -n "$miui_hz" ] && [ "$miui_hz" != "null" ] && echo "HyperOS miui_refresh_rate: $miui_hz"
    dumpsys display 2>/dev/null | grep -oE "renderFrameRate [0-9.]+" | head -n 1
    echo ""
    echo "-- ART App Compilation Summary --"
    dumpsys package dexopt 2>/dev/null | grep "status=" | sed -E "s/.*\[status=([^]]+)\].*/\1/" | sort | uniq -c | sort -rn | head -n 8
  ' | tr -d '\r'
  [[ -n "$rates_str" ]] && echo "Supported display refresh rates: ${rates_str} Hz"
}

apply_boost() {
  require_shell
  echo "============================================"
  echo "  REDMI PULSE — Adaptive Reversible Boost"
  echo "  (No apps uninstalled. No data cleared.)"
  echo "============================================"

  local cur_w cur_t cur_a cur_blur cur_wall cur_hz cur_min cur_peak cur_speed cur_speed_en mem_kb mem_gib
  cur_w="$(run_sh "settings get global window_animation_scale" | tr -d '\r')"
  cur_t="$(run_sh "settings get global transition_animation_scale" | tr -d '\r')"
  cur_a="$(run_sh "settings get global animator_duration_scale" | tr -d '\r')"
  cur_blur="$(run_sh "settings get global disable_window_blurs" | tr -d '\r')"
  cur_wall="$(run_sh "settings get global wallpaper_animation_supported" | tr -d '\r')"
  cur_hz="$(run_sh "settings get secure miui_refresh_rate" | tr -d '\r')"
  cur_min="$(run_sh "settings get system min_refresh_rate" | tr -d '\r')"
  cur_peak="$(run_sh "settings get system peak_refresh_rate" | tr -d '\r')"
  cur_speed="$(run_sh "settings get system speed_mode" | tr -d '\r')"
  cur_speed_en="$(run_sh "settings get secure speed_mode_enable" | tr -d '\r')"
  mem_kb="$(run_sh "awk '/^MemTotal:/{print \$2}' /proc/meminfo" | tr -d '\r')"
  mem_gib="$(awk -v k="${mem_kb:-0}" 'BEGIN{printf "%.1f", k/1048576}')"
  echo "Detected RAM: ${mem_gib} GiB"

  echo ""
  echo "1) Animation scales (current: $cur_w / $cur_t / $cur_a)"
  if ask_yes_no "Set animation scales to 0.5x for snappier transitions?"; then
    save_original "ORIG_ANIM_W" "$cur_w"
    save_original "ORIG_ANIM_T" "$cur_t"
    save_original "ORIG_ANIM_A" "$cur_a"
    run_sh "settings put global window_animation_scale 0.5 && settings put global transition_animation_scale 0.5 && settings put global animator_duration_scale 0.5"
    echo "   Applied 0.5x animation scales."
  elif ask_yes_no "Set animation scales to 0.0 (instant transitions)?"; then
    save_original "ORIG_ANIM_W" "$cur_w"
    save_original "ORIG_ANIM_T" "$cur_t"
    save_original "ORIG_ANIM_A" "$cur_a"
    run_sh "settings put global window_animation_scale 0.0 && settings put global transition_animation_scale 0.0 && settings put global animator_duration_scale 0.0"
    echo "   Applied 0.0 animation scales."
  fi

  echo ""
  echo "2) Window blurs & wallpaper zoom (current blur_off=$cur_blur, wallpaper_anim=$cur_wall)"
  if ask_yes_no "Disable window blurs & wallpaper zoom to reduce GPU load?"; then
    save_original "ORIG_BLUR" "$cur_blur"
    save_original "ORIG_WALL" "$cur_wall"
    run_sh "settings put global disable_window_blurs 1 && settings put global wallpaper_animation_supported 0"
    echo "   Disabled window blurs and wallpaper animation."
  fi

  local rates_list=()
  while IFS= read -r r; do
    [[ -n "$r" ]] && rates_list+=("$r")
  done < <(detect_supported_rates)

  if (( ${#rates_list[@]} > 1 )); then
    echo ""
    echo "3) Display refresh rate (detected supported rates: ${rates_list[*]} Hz)"
    local i=1
    for r in "${rates_list[@]}"; do
      echo "   $i) ${r} Hz"
      i=$((i + 1))
    done
    echo "   s) Skip"
    read -r -p "Choose refresh rate [1-${#rates_list[@]} or s]: " hz_choice || hz_choice="s"
    if [[ "$hz_choice" =~ ^[0-9]+$ ]] && (( hz_choice >= 1 && hz_choice <= ${#rates_list[@]} )); then
      local target_hz="${rates_list[$((hz_choice - 1))]}"
      local cur_user_hz cur_match_fps
      cur_user_hz="$(run_sh "settings get system user_refresh_rate" | tr -d '\r')"
      cur_match_fps="$(run_sh "cmd display get-match-content-frame-rate-pref 2>/dev/null" | tr -d '\r' | grep -oE '[0-9]+$' || true)"
      save_original "ORIG_MIN_HZ" "$cur_min"
      save_original "ORIG_PEAK_HZ" "$cur_peak"
      save_original "ORIG_USER_HZ" "$cur_user_hz"
      save_original "ORIG_MATCH_FPS" "$cur_match_fps"
      run_sh "settings put system min_refresh_rate $target_hz && settings put system peak_refresh_rate $target_hz && settings put system user_refresh_rate $target_hz"
      if (( target_hz > 60 )); then
        run_sh "cmd display set-match-content-frame-rate-pref 0" >/dev/null 2>&1 || true
      fi
      if [[ -n "$cur_hz" && "$cur_hz" != "null" ]]; then
        save_original "ORIG_MIUI_HZ" "$cur_hz"
        run_sh "settings put secure miui_refresh_rate $target_hz"
      fi
      echo "   Applied ${target_hz} Hz refresh rate."
    fi
  fi

  if [[ "$cur_speed" == "0" || "$cur_speed" == "1" ]]; then
    echo ""
    echo "4) HyperOS Speed Mode detected (current speed_mode=$cur_speed)"
    if ask_yes_no "Enable HyperOS Speed Mode?"; then
      save_original "ORIG_SPEED_MODE" "$cur_speed"
      save_original "ORIG_SPEED_MODE_EN" "$cur_speed_en"
      run_sh "settings put system speed_mode 1 && settings put secure speed_mode_enable 1"
      echo "   Enabled HyperOS Speed Mode."
    fi
  fi

  if (( ${mem_kb:-0} > 0 && ${mem_kb:-0} <= 4718592 )); then
    echo ""
    echo "5) Low-RAM memory & OOM optimization (${mem_gib} GiB detected — until next reboot)"
    if ask_yes_no "Enable OOM re-ranking, proactive low-swap cleanup & 24-slot cap to reduce swap thrashing?"; then
      run_sh "device_config put activity_manager max_cached_processes 24 && device_config put activity_manager use_oom_re_ranking true && device_config put activity_manager proactive_kills_enabled true && device_config put activity_manager low_swap_threshold_percent 0.25 && device_config put activity_manager bg_current_drain_auto_restrict_abusive_apps_enabled true" >/dev/null 2>&1 || true
      echo "   Applied low-RAM ActivityManager tuning."
    fi
  else
    echo ""
    echo "5) Memory tuning: skipped 24-app cap because this phone has ${mem_gib} GiB RAM."
    if ask_yes_no "Enable Android OOM re-ranking & proactive swap cleanup (until reboot)?"; then
      run_sh "device_config put activity_manager use_oom_re_ranking true && device_config put activity_manager proactive_kills_enabled true && device_config put activity_manager bg_current_drain_auto_restrict_abusive_apps_enabled true" >/dev/null 2>&1 || true
      echo "   Enabled OOM re-ranking & proactive cleanup."
    fi
  fi

  local cur_freezer powmillet
  powmillet="$(run_sh "getprop persist.sys.powmillet.enable" | tr -d '\r')"
  if [[ "${powmillet,,}" == "true" ]]; then
    echo "   Skipped Cached Apps Freezer: overridden by Xiaomi powmillet (use_freezer=false)."
  else
    cur_freezer="$(run_sh "settings get global cached_apps_freezer" | tr -d '\r')"
    if ask_yes_no "Enable Android Cached Apps Freezer to pause background apps instead of swapping them? (current=${cur_freezer})"; then
      save_original "ORIG_APP_FREEZER" "$cur_freezer"
      run_sh "settings put global cached_apps_freezer enabled" >/dev/null 2>&1 || true
      echo "   Enabled Android Cached Apps Freezer."
    fi
  fi

  local cur_act_log cur_binder cur_wifi_scan cur_ble_scan
  cur_act_log="$(run_sh "settings get global activity_starts_logging_enabled" | tr -d '\r')"
  cur_binder="$(run_sh "settings get global binder_calls_stats" | tr -d '\r')"
  cur_wifi_scan="$(run_sh "settings get global wifi_scan_always_enabled" | tr -d '\r')"
  cur_ble_scan="$(run_sh "settings get global ble_scan_always_enabled" | tr -d '\r')"

  echo ""
  echo "6) System-server profiling & jank telemetry overhead"
  if ask_yes_no "Disable background Looper/Binder/Jank profiling to reduce CPU overhead?"; then
    save_original "ORIG_ACT_LOG" "$cur_act_log"
    save_original "ORIG_BINDER_STATS" "$cur_binder"
    save_original "ORIG_LOOPER_DISABLED" "1"
    run_sh "settings put global activity_starts_logging_enabled 0 && settings put global binder_calls_stats enabled=false" >/dev/null 2>&1 || true
    run_sh "device_config put interaction_jank_monitor enabled false" >/dev/null 2>&1 || true
    run_sh "cmd looper_stats disable && cmd looper_stats reset" >/dev/null 2>&1 || true
    run_sh "cmd power set-adaptive-power-saver-enabled false" >/dev/null 2>&1 || true
    echo "   Disabled system-server profiling overhead."
  fi

  echo ""
  echo "7) Always-on background Wi-Fi/BLE radio scans (wifi=$cur_wifi_scan, ble=$cur_ble_scan)"
  if ask_yes_no "Disable always-on Wi-Fi/BLE background scans (normal Wi-Fi/BT still work when on)?"; then
    save_original "ORIG_WIFI_SCAN" "$cur_wifi_scan"
    save_original "ORIG_BLE_SCAN" "$cur_ble_scan"
    run_sh "settings put global wifi_scan_always_enabled 0 && settings put global ble_scan_always_enabled 0"
    echo "   Disabled always-on background Wi-Fi/BLE scanning."
  fi

  echo ""
  echo "8) Call-path Doze protection (Dialer & Phone)"
  if ask_yes_no "Whitelist your Dialer & Phone app from Doze battery throttling?"; then
    local dialer_pkg existing_wl
    dialer_pkg="$(run_sh 'cmd role get-role-holders android.app.role.DIALER 2>/dev/null' | tr -d '\r' | grep -oE '[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)+' | head -n1)"
    existing_wl="$(run_sh 'cmd deviceidle whitelist' | tr -d '\r')"
    for cp in "${dialer_pkg:-com.google.android.dialer}" com.android.phone; do
      if run_sh "pm path $cp" >/dev/null 2>&1; then
        if ! grep -q ",$cp," <<<"$existing_wl"; then
          mkdir -p "$STATE_DIR"
          printf 'WHITELIST\t%s\n' "$cp" >> "$STATE_DIR/appops.undo"
        fi
        run_sh "cmd deviceidle whitelist +$cp && am set-standby-bucket $cp active" >/dev/null 2>&1 || true
      fi
    done
    echo "   Protected call-path apps."
  fi

  local cur_rt_list turbosched cur_ad cur_dbg_log cur_upl_log cur_mag
  cur_rt_list="$(run_sh "settings get system rt_pkg_white_list" | tr -d '\r')"
  turbosched="$(run_sh "getprop persist.sys.turbosched.enable" | tr -d '\r')"
  if [[ "${turbosched,,}" == "false" || "$turbosched" == "0" ]]; then
    echo "   Skipped HyperOS RT scheduler list: TurboSched is disabled in firmware."
  elif [[ -n "$cur_rt_list" && "$cur_rt_list" != "null" ]]; then
    echo ""
    echo "9) HyperOS Real-Time Scheduler whitelist"
    if ask_yes_no "Add core UI apps (launcher, dialer, SystemUI, keyboard, Settings) to HyperOS RT scheduler?"; then
      save_original "ORIG_RT_LIST" "$cur_rt_list"
      local merged="$cur_rt_list" cp
      for cp in $(detect_core_packages); do
        case "$cp" in
          com.google.android.gms|com.android.vending|com.google.android.webview|com.android.webview) continue ;;
        esac
        if [[ ",$merged," != *",$cp,"* ]]; then
          merged="${merged},$cp"
        fi
      done
      run_sh "settings put system rt_pkg_white_list '$merged'"
      echo "   Updated HyperOS RT scheduler whitelist."
    fi
  fi

  cur_ad="$(run_sh "settings get global personalized_ad_enabled" | tr -d '\r')"
  cur_dbg_log="$(run_sh "settings get secure upload_debug_log_pref" | tr -d '\r')"
  cur_upl_log="$(run_sh "settings get secure upload_log_pref" | tr -d '\r')"
  cur_mag="$(run_sh "settings get secure lock_screen_magazine_status" | tr -d '\r')"
  local cur_offline_find cur_xiaoai_scan
  cur_offline_find="$(run_sh "settings get global OFFLINE_FIND_SCAN" | tr -d '\r')"
  cur_xiaoai_scan="$(run_sh "settings get global bluetooth_support_xiao_ai_scan" | tr -d '\r')"
  if [[ "$cur_ad" != "null" || "$cur_dbg_log" != "null" || "$cur_offline_find" != "null" ]]; then
    echo ""
    echo "10) HyperOS personalized ads, offline scans & background log uploads"
    if ask_yes_no "Disable HyperOS personalized ads, offline/XiaoAi scans & telemetry log upload flags?"; then
      [[ "$cur_ad" != "null" ]] && save_original "ORIG_AD_EN" "$cur_ad" && run_sh "settings put global personalized_ad_enabled 0"
      [[ "$cur_dbg_log" != "null" ]] && save_original "ORIG_DBG_LOG" "$cur_dbg_log" && run_sh "settings put secure upload_debug_log_pref 0"
      [[ "$cur_upl_log" != "null" ]] && save_original "ORIG_UPL_LOG" "$cur_upl_log" && run_sh "settings put secure upload_log_pref 0"
      [[ "$cur_mag" != "null" ]] && save_original "ORIG_MAG" "$cur_mag" && run_sh "settings put secure lock_screen_magazine_status 0"
      [[ "$cur_offline_find" != "null" ]] && save_original "ORIG_OFFLINE_FIND" "$cur_offline_find" && run_sh "settings put global OFFLINE_FIND_SCAN 0"
      [[ "$cur_xiaoai_scan" != "null" ]] && save_original "ORIG_XIAOAI_SCAN" "$cur_xiaoai_scan" && run_sh "settings put global bluetooth_support_xiao_ai_scan 0"
      echo "   Disabled HyperOS ad, scan & log upload flags."
    fi
  fi

  echo ""
  echo "11) Contain background ad, telemetry & lockscreen carousel bloat (zero uninstalls)"
  if ask_yes_no "Restrict background execution & force-stop installed Xiaomi/Facebook ad daemons to reclaim RAM?"; then
    local bp cur_bp mode_bp
    for bp in com.miui.msa.global com.miui.analytics com.miui.daemon com.miui.android.fashiongallery \
              com.mi.appfinder com.xiaomi.mipicks com.xiaomi.discover com.xiaomi.aicr \
              com.facebook.services com.facebook.system com.facebook.appmanager; do
      if run_sh "pm path $bp" >/dev/null 2>&1; then
        cur_bp="$(run_sh "cmd appops get $bp RUN_ANY_IN_BACKGROUND" | tr -d '\r')"
        mode_bp="allow"
        if [[ "$cur_bp" =~ RUN_ANY_IN_BACKGROUND:\ ([A-Za-z_]+) ]]; then
          mode_bp="${BASH_REMATCH[1]}"
        elif [[ "$cur_bp" =~ Default\ mode:\ ([A-Za-z_]+) ]]; then
          mode_bp="${BASH_REMATCH[1]}"
        fi
        mkdir -p "$STATE_DIR"
        printf 'APPOP\t%s\t%s\n' "$bp" "$mode_bp" >> "$STATE_DIR/appops.undo"
        run_sh "cmd appops set $bp RUN_ANY_IN_BACKGROUND ignore && cmd appops set $bp RUN_IN_BACKGROUND ignore; am set-standby-bucket $bp restricted; am force-stop $bp" >/dev/null 2>&1 || true
      fi
    done
    echo "   Contained background ad/telemetry bloat (also set a static wallpaper or disable Wallpaper Carousel in Settings to clear any cached lockscreen ad)."
  fi

  echo ""
  echo "Done! Saved original values in $UNDO_FILE."
}

compile_menu() {
  require_shell
  echo "============================================"
  echo "  REDMI PULSE — ART App Compilation"
  echo "============================================"
  echo "  1) Compile this phone's core apps (launcher, dialer, SMS, keyboard, SystemUI, Settings)"
  echo "  2) Choose & search any installed app to compile"
  echo "  q) Back"
  read -r -p "Choose 1, 2, or q: " mode || return 0
  case "$mode" in
    1)
      local core_pkgs
      core_pkgs="$(detect_core_packages)"
      if [[ -z "$core_pkgs" ]]; then
        echo "No core packages discovered."
        return 0
      fi
      echo "Discovered core packages on this phone:"
      printf '  • %s\n' $core_pkgs
      echo "Choose compilation mode:"
      echo "  1) speed-profile (balanced — hot paths)"
      echo "  2) speed (maximum — full AOT native machine code)"
      read -r -p "Choose 1 or 2 [1]: " cmode || cmode="1"
      local cflag="speed-profile"
      [[ "$cmode" == "2" ]] && cflag="speed"
      if ! ask_yes_no "Compile these core packages with $cflag?"; then
        echo "Cancelled."
        return 0
      fi
      for p in $core_pkgs; do
        local pkg_cflag="$cflag"
        case "$p" in
          com.google.android.gms|com.android.vending|com.google.android.webview|com.android.webview)
            [[ "$cflag" == "speed" ]] && pkg_cflag="speed-profile"
            ;;
        esac
        printf 'Compiling %-42s ' "$p"
        run_sh "cmd package compile -m $pkg_cflag -f $p" 2>&1 | tr -d '\r'
        run_sh "cmd package compile -m $pkg_cflag --secondary-dex -f $p" >/dev/null 2>&1 || true
      done
      ;;
    2)
      local pkg
      pkg="$(pick_launchable_package)" || return 0
      if ask_yes_no "Compile $pkg with speed-profile (primary + secondary dex)?"; then
        run_sh "cmd package compile -m speed-profile -f $pkg" | tr -d '\r'
        run_sh "cmd package compile -m speed-profile --secondary-dex -f $pkg" >/dev/null 2>&1 || true
      fi
      ;;
    *) return 0 ;;
  esac
}

restrict_app() {
  require_shell
  echo "============================================"
  echo "  REDMI PULSE — Background App Restriction"
  echo "============================================"
  echo "Tip: Avoid restricting your dialer, messaging, VPN, clock, or banking apps."
  local pkg cur_mode
  pkg="$(pick_launchable_package)" || return 0
  cur_mode="$(run_sh "cmd appops get $pkg RUN_ANY_IN_BACKGROUND" | tr -d '\r')"
  echo "Current background rule for $pkg:"
  echo "  $cur_mode"
  if ask_yes_no "Restrict background execution for $pkg?"; then
    local mode_val="allow"
    if [[ "$cur_mode" =~ RUN_ANY_IN_BACKGROUND:\ ([A-Za-z_]+) ]]; then
      mode_val="${BASH_REMATCH[1]}"
    elif [[ "$cur_mode" =~ Default\ mode:\ ([A-Za-z_]+) ]]; then
      mode_val="${BASH_REMATCH[1]}"
    fi
    mkdir -p "$STATE_DIR"
    printf 'APPOP\t%s\t%s\n' "$pkg" "$mode_val" >> "$STATE_DIR/appops.undo"
    run_sh "cmd appops set $pkg RUN_ANY_IN_BACKGROUND ignore && cmd appops set $pkg RUN_IN_BACKGROUND ignore; am set-standby-bucket $pkg restricted" >/dev/null 2>&1 || true
    echo "Restricted $pkg (saved prior mode '$mode_val' for Undo)."
  fi
}

swap_bench() {
  require_shell
  echo "Measuring live zRAM swap traffic for 15 seconds..."
  run_sh '
    grep -E "^pswp(in|out)" /proc/vmstat; cat /proc/uptime
    sleep 15
    echo SEP
    grep -E "^pswp(in|out)" /proc/vmstat; cat /proc/uptime
  ' | tr -d '\r' | awk '
    /SEP/{after=1; next}
    /^pswpin/{if(after)i2=$2; else i1=$2}
    /^pswpout/{if(after)o2=$2; else o1=$2}
    /^[0-9]+\.[0-9]+ /{if(after)u2=$1; else u1=$1}
    END{
      dt=u2-u1;
      if(dt>0.5){
        printf "  Window: %.1fs | Swap-in: %.3f GiB/h | Swap-out: %.3f GiB/h\n", dt, ((i2-i1)*4096/1073741824)/(dt/3600), ((o2-o1)*4096/1073741824)/(dt/3600);
      } else {
        print "  Could not measure swap counters.";
      }
    }
  '
}

undo_changes() {
  require_shell
  local did_anything=0
  if [[ -f "$UNDO_FILE" ]]; then
    # shellcheck disable=SC1090
    source "$UNDO_FILE"
    echo "Restoring saved system settings..."
    restore_key() {
      local ns="$1" key="$2" val="$3"
      if [[ -z "$val" || "$val" == "null" ]]; then
        run_sh "settings delete $ns $key" >/dev/null 2>&1 || true
      else
        run_sh "settings put $ns $key $val" >/dev/null 2>&1 || true
      fi
    }
    [[ "${ORIG_ANIM_W+x}" ]] && restore_key global window_animation_scale "$ORIG_ANIM_W"
    [[ "${ORIG_ANIM_T+x}" ]] && restore_key global transition_animation_scale "$ORIG_ANIM_T"
    [[ "${ORIG_ANIM_A+x}" ]] && restore_key global animator_duration_scale "$ORIG_ANIM_A"
    [[ "${ORIG_BLUR+x}" ]]   && restore_key global disable_window_blurs "$ORIG_BLUR"
    [[ "${ORIG_WALL+x}" ]]   && restore_key global wallpaper_animation_supported "$ORIG_WALL"
    [[ "${ORIG_MIN_HZ+x}" ]] && restore_key system min_refresh_rate "$ORIG_MIN_HZ"
    [[ "${ORIG_PEAK_HZ+x}" ]] && restore_key system peak_refresh_rate "$ORIG_PEAK_HZ"
    [[ "${ORIG_USER_HZ+x}" ]] && restore_key system user_refresh_rate "$ORIG_USER_HZ"
    [[ "${ORIG_MATCH_FPS+x}" ]] && [[ -n "$ORIG_MATCH_FPS" ]] && run_sh "cmd display set-match-content-frame-rate-pref $ORIG_MATCH_FPS" >/dev/null 2>&1 || true
    [[ "${ORIG_MIUI_HZ+x}" ]] && restore_key secure miui_refresh_rate "$ORIG_MIUI_HZ"
    [[ "${ORIG_SPEED_MODE+x}" ]] && restore_key system speed_mode "$ORIG_SPEED_MODE"
    [[ "${ORIG_SPEED_MODE_EN+x}" ]] && restore_key secure speed_mode_enable "$ORIG_SPEED_MODE_EN"
    [[ "${ORIG_ACT_LOG+x}" ]] && restore_key global activity_starts_logging_enabled "$ORIG_ACT_LOG"
    [[ "${ORIG_BINDER_STATS+x}" ]] && restore_key global binder_calls_stats "$ORIG_BINDER_STATS"
    [[ "${ORIG_WIFI_SCAN+x}" ]] && restore_key global wifi_scan_always_enabled "$ORIG_WIFI_SCAN"
    [[ "${ORIG_BLE_SCAN+x}" ]] && restore_key global ble_scan_always_enabled "$ORIG_BLE_SCAN"
    [[ "${ORIG_APP_FREEZER+x}" ]] && restore_key global cached_apps_freezer "$ORIG_APP_FREEZER"
    [[ "${ORIG_RT_LIST+x}" ]] && restore_key system rt_pkg_white_list "$ORIG_RT_LIST"
    [[ "${ORIG_AD_EN+x}" ]] && restore_key global personalized_ad_enabled "$ORIG_AD_EN"
    [[ "${ORIG_DBG_LOG+x}" ]] && restore_key secure upload_debug_log_pref "$ORIG_DBG_LOG"
    [[ "${ORIG_UPL_LOG+x}" ]] && restore_key secure upload_log_pref "$ORIG_UPL_LOG"
    [[ "${ORIG_MAG+x}" ]] && restore_key secure lock_screen_magazine_status "$ORIG_MAG"
    [[ "${ORIG_OFFLINE_FIND+x}" ]] && restore_key global OFFLINE_FIND_SCAN "$ORIG_OFFLINE_FIND"
    [[ "${ORIG_XIAOAI_SCAN+x}" ]] && restore_key global bluetooth_support_xiao_ai_scan "$ORIG_XIAOAI_SCAN"
    [[ "${ORIG_LOOPER_DISABLED+x}" ]] && run_sh "cmd looper_stats enable && cmd power set-adaptive-power-saver-enabled true" >/dev/null 2>&1 || true
    run_sh "device_config delete activity_manager max_cached_processes; device_config delete activity_manager use_oom_re_ranking; device_config delete activity_manager proactive_kills_enabled; device_config delete activity_manager low_swap_threshold_percent; device_config delete activity_manager bg_current_drain_auto_restrict_abusive_apps_enabled; device_config delete interaction_jank_monitor enabled" >/dev/null 2>&1 || true
    rm -f "$UNDO_FILE"
    did_anything=1
  fi

  if [[ -f "$STATE_DIR/appops.undo" ]]; then
    echo "Restoring saved app background permissions..."
    while IFS=$'\t' read -r kind pkg prev_mode; do
      if [[ "$kind" == "APPOP" && -n "$pkg" && -n "$prev_mode" ]]; then
        run_sh "cmd appops set $pkg RUN_ANY_IN_BACKGROUND $prev_mode && cmd appops set $pkg RUN_IN_BACKGROUND $prev_mode; am set-standby-bucket $pkg active" >/dev/null 2>&1 || true
        echo "  Restored $pkg -> $prev_mode"
      elif [[ "$kind" == "WHITELIST" && -n "$pkg" ]]; then
        run_sh "cmd deviceidle whitelist -$pkg" >/dev/null 2>&1 || true
        echo "  Removed $pkg from Doze whitelist"
      fi
    done < "$STATE_DIR/appops.undo"
    rm -f "$STATE_DIR/appops.undo"
    did_anything=1
  fi

  if [[ "$did_anything" -eq 0 ]]; then
    echo "No saved undo state found in $STATE_DIR."
  else
    echo "All saved settings restored."
  fi
}

menu() {
  while true; do
    echo ""
    echo "REDMI PULSE — On-Phone Menu"
    echo "  1  Check phone health (read-only)"
    echo "  2  Guided Speed Boost (adapts to your screen Hz & RAM)"
    echo "  3  ART compile core apps or pick an app"
    echo "  4  Restrict a heavy background app"
    echo "  5  Measure live zRAM swap thrashing rate (15s)"
    echo "  6  Undo saved changes"
    echo "  q  Quit"
    read -r -p "Choose 1-6 or q: " choice || exit 0
    case "$choice" in
      1) scan_phone ;;
      2) apply_boost ;;
      3) compile_menu ;;
      4) restrict_app ;;
      5) swap_bench ;;
      6) undo_changes ;;
      q|Q) exit 0 ;;
      *) echo "Please choose 1-6 or q." ;;
    esac
  done
}

case "${1:-menu}" in
  scan|status) scan_phone ;;
  boost|apply) apply_boost ;;
  compile)     compile_menu ;;
  restrict)    restrict_app ;;
  swap)        swap_bench ;;
  undo|revert) undo_changes ;;
  menu)        menu ;;
  *) echo "Usage: $0 [scan|boost|compile|restrict|swap|undo|menu]"; exit 2 ;;
esac
