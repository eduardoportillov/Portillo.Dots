#!/usr/bin/env bash
set -euo pipefail

SOURCE="${BASH_SOURCE[0]}"
while [[ -L "$SOURCE" ]]; do
  DIRECTORY="$(cd -P "$(dirname "$SOURCE")" && pwd)"
  SOURCE="$(readlink "$SOURCE")"
  [[ "$SOURCE" == /* ]] || SOURCE="$DIRECTORY/$SOURCE"
done
REPO_DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
source "$REPO_DIR/installer/components.sh"
source "$REPO_DIR/installer/common.sh"
source "$REPO_DIR/installer/profiles.sh"
source "$REPO_DIR/installer/workstation.sh"
source "$REPO_DIR/installer/editors.sh"
source "$REPO_DIR/installer/opencode.sh"
source "$REPO_DIR/installer/pi.sh"

PROFILE=""
CONFIG_ONLY=false
MODE=install
DRY_RUN=false
UPGRADE=false
HARDWARE=false
HARDWARE_ONLY=false
CHANGE_SHELL=false
TIMEZONE=""
TMUX_VISUAL=false
INTERACTIVE=false
PACKAGE_MANAGER=auto
OPENCODE_TEMPLATE=false

usage() {
  cat <<'EOF'
Usage: bash setup.sh --profile workstation|server [OPTIONS]

Profiles (not OpenCode versions):
  workstation  Dev Workstation: development tools, shell, editors and desktop
  server       Remote Server: CLI essentials, same LazyVim/tmux identity, OpenCode

Options:
  --config-only         Apply user configurations only (no packages or sudo)
  --check               Read-only verification of the selected profile
  --check-sudo          Authenticate once and verify root identity; no system changes
  --harden-existing-service  Replace the matching legacy Linux service script link only
  --dry-run             Show actions without writing files or using the network
  --upgrade             Update installed tools explicitly
  --package-manager     auto|native|brew (brew must already exist on Linux)
  --hardware            Opt in to Linux hardware settings (workstation only)
  --apply-linux, -L     Apply only those hardware settings (workstation only)
  --change-shell        Opt in to changing the login shell to Zsh
  --timezone IANA       Opt in to setting the system timezone (Linux only)
  --tmux-visual         Compatibility flag (server); shared tmux theme is now default
  --opencode-template   Use the custom template + opencode/.env (manual V2 plugin review)
  --interactive, -i     Confirm the installation summary before proceeding
  --yes, -y             Accept the summary (never bypasses sudo authentication)
  --help, -h            Show this help

No profile: offer a menu in a terminal; require --profile in automation.
One privileged phase; no new sudoers privileges. A matching legacy rule may be retired.
EOF
}

require_value() {
  [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || die "Missing value for $1"
}

select_mode() {
  [[ "$MODE" == install || "$MODE" == "$1" ]] || die "--$1 cannot be combined with --$MODE"
  MODE="$1"
}

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --profile)
        require_value "$@"; PROFILE="$2"; shift 2
        case "$PROFILE" in workstation|server) ;; *) die "Invalid profile: $PROFILE" ;; esac
        ;;
      --package-manager)
        require_value "$@"; PACKAGE_MANAGER="$2"; shift 2
        case "$PACKAGE_MANAGER" in auto|native|brew) ;; *) die "Invalid package manager: $PACKAGE_MANAGER" ;; esac
        ;;
      --config-only) select_mode config-only; CONFIG_ONLY=true; shift ;;
      --check|--check-sudo|--harden-existing-service) select_mode "${1#--}"; shift ;;
      --dry-run) DRY_RUN=true; shift ;;
      --upgrade) UPGRADE=true; shift ;;
      --hardware) HARDWARE=true; shift ;;
      --apply-linux|-L) select_mode apply-linux; HARDWARE=true; HARDWARE_ONLY=true; shift ;;
      --change-shell) CHANGE_SHELL=true; shift ;;
      --timezone)
        require_value "$@"; TIMEZONE="$2"; shift 2
        [[ "$TIMEZONE" =~ ^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*$ ]] \
          || die "Invalid timezone name: $TIMEZONE"
        ;;
      --tmux-visual) TMUX_VISUAL=true; shift ;;
      --opencode-template) OPENCODE_TEMPLATE=true; shift ;;
      --interactive|-i) INTERACTIVE=true; shift ;;
      --yes|-y) INTERACTIVE=false; shift ;;
      --help|-h) usage; exit 0 ;;
      *) die "Unknown option: $1" ;;
    esac
  done
}

main() {
  parse_args "$@"
  if [[ -z "$PROFILE" ]]; then
    [[ -t 0 ]] || die "Choose --profile workstation or --profile server"
    printf '1. Dev Workstation — complete development environment\n2. Remote Server — tools for SSH servers\n'
    read -r -p 'Profile [1/2]: ' choice
    case "$choice" in 1) PROFILE=workstation ;; 2) PROFILE=server ;; *) die 'Invalid profile' ;; esac
  fi
  case "$PROFILE" in workstation|server) ;; *) die "Invalid profile: $PROFILE" ;; esac
  case "$PACKAGE_MANAGER" in auto|native|brew) ;; *) die "Invalid package manager: $PACKAGE_MANAGER" ;; esac
  [[ "$PROFILE" != server || "$HARDWARE" == false ]] \
    || die 'Server never changes hardware settings'
  [[ "$PROFILE" != workstation || "$TMUX_VISUAL" == false ]] \
    || die '--tmux-visual is a Server-only option'
  if [[ "$MODE" != install ]]; then
    [[ "$UPGRADE" == false && "$CHANGE_SHELL" == false && -z "$TIMEZONE" && "$TMUX_VISUAL" == false ]] \
      || die "--$MODE cannot be combined with modifying options"
    [[ "$MODE" == apply-linux || "$HARDWARE" == false ]] || die "--$MODE cannot change hardware"
  fi
  if [[ "$MODE" == check-sudo || "$MODE" == harden-existing-service ]]; then
    [[ "$OPENCODE_TEMPLATE" == false ]] || die "--$MODE cannot configure OpenCode"
  fi
  [[ "$MODE" != harden-existing-service || "$PROFILE" == workstation ]] \
    || die '--harden-existing-service requires workstation'
  detect_platform
  if [[ "$DRY_RUN" == true ]]; then
    show_actions
    if [[ -n "$TIMEZONE" ]]; then
      if [[ "$PLATFORM" == linux ]]; then
        info "Preview only: set system timezone to $TIMEZONE"
      else
        info 'Preview only: timezone changes are unavailable on this platform'
      fi
    fi
    if [[ "$HARDWARE" == true && "$PLATFORM" != linux ]]; then
      info 'Preview only: hardware settings are unavailable on this platform'
    fi
    if [[ "$MODE" == harden-existing-service && "$PLATFORM" != linux ]]; then
      info 'Preview only: service hardening is unavailable on this platform'
    fi
    return 0
  fi
  [[ "$HARDWARE" == false || "$PLATFORM" == linux ]] || die 'Hardware settings require Linux'
  [[ "$MODE" != harden-existing-service || "$PLATFORM" == linux ]] || die 'Existing service hardening requires Linux'
  if [[ -n "$TIMEZONE" ]]; then
    [[ "$PLATFORM" == linux ]] || die '--timezone is supported on Linux only'
    [[ -f "/usr/share/zoneinfo/$TIMEZONE" ]] || die "Unknown IANA timezone: $TIMEZONE"
  fi
  if [[ "$MODE" == check ]]; then
    local outcome=0
    verify_profile || outcome=1
    print_summary
    return "$outcome"
  fi
  show_actions
  [[ "$EUID" -ne 0 ]] || die 'Run setup as your normal user, not root'
  if [[ "$INTERACTIVE" == true ]]; then
    read -r -p 'Proceed? [y/N]: ' answer
    [[ "$answer" =~ ^[Yy]$ ]] || return 0
  fi
  if [[ "$MODE" == check-sudo || "$MODE" == harden-existing-service ]]; then
    command -v sudo >/dev/null 2>&1 || die 'sudo is required for this identity check'
    LOG=/dev/null
    if [[ "$MODE" == check-sudo ]]; then privileged_phase check; else privileged_phase harden; fi
    return
  fi
  initialize_state
  trap cleanup_setup EXIT
  preflight
  if [[ "$CONFIG_ONLY" == false ]]; then
    if needs_privileged_phase; then
      privileged_phase
    else
      info 'No privileged phase required for this platform/options; sudo is not invoked'
    fi
    [[ "$HARDWARE_ONLY" == false ]] || return 0
    install_profile
  fi
  configure_profile
  local outcome=0
  if [[ "$CONFIG_ONLY" == false ]]; then
    verify_profile || outcome=1
  else
    verify_configs || outcome=1
  fi
  print_summary
  if [[ "$outcome" -eq 0 ]]; then
    info "Completed: $PROFILE. Log: $LOG"
  else
    warn "Completed WITH FAILURES: $PROFILE. Log: $LOG"
  fi
  return "$outcome"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
