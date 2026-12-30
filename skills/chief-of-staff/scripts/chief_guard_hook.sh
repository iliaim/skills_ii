#!/bin/sh
# Fast-path POSIX wrapper for chief_guard.py.
# Exits immediately without spawning Python unless SKILLS_II_ROLE is "chief"
# (case-insensitive after trimming whitespace). Fails closed for Chief sessions
# if Python or chief_guard.py is missing or exits unexpectedly.

agy_mode=0
if [ "${1:-}" = "--agy" ]; then
    agy_mode=1
    shift
fi

is_chief=0
case "${SKILLS_II_ROLE:-}" in
    *[cC][hH][iI][eE][fF]*)
        role="$SKILLS_II_ROLE"
        ws=$(printf ' \t\n\r\v\f')
        role="${role#"${role%%[!"$ws"]*}"}"
        role="${role%"${role##*[!"$ws"]}"}"
        case "$role" in
            [cC][hH][iI][eE][fF]) is_chief=1 ;;
        esac
        ;;
esac

if [ "$is_chief" -ne 1 ]; then
    if [ "$agy_mode" -eq 1 ]; then
        printf '{"decision":"allow"}\n'
    fi
    exit 0
fi

fail_closed() {
    msg="Chief of Staff guard unavailable or failed closed."
    if [ "$agy_mode" -eq 1 ]; then
        printf '{"decision":"deny","reason":"%s"}\n' "$msg"
        exit 0
    fi
    printf '%s\n' "$msg" >&2
    exit 2
}

script_path="$0"
case "$script_path" in
    */*) ;;
    *) fail_closed ;;
esac

link_hops=0
while [ -L "$script_path" ] && [ "$link_hops" -lt 16 ]; do
    link_target="$(readlink "$script_path" 2>/dev/null)" || fail_closed
    case "$link_target" in
        /*) script_path="$link_target" ;;
        *) script_path="${script_path%/*}/$link_target" ;;
    esac
    link_hops=$((link_hops + 1))
done
[ ! -L "$script_path" ] || fail_closed

script_dir_raw="${script_path%/*}"
[ -n "$script_dir_raw" ] || script_dir_raw="/"
script_dir="$(CDPATH='' cd -P -- "$script_dir_raw" 2>/dev/null && pwd -P)" || fail_closed

guard_py="$script_dir/chief_guard.py"
[ -f "$guard_py" ] && [ ! -L "$guard_py" ] || fail_closed
command -v python3 >/dev/null 2>&1 || fail_closed

python3 -I "$guard_py"
rc=$?
if [ "$agy_mode" -eq 1 ]; then
    if [ "$rc" -eq 0 ]; then
        exit 0
    fi
    fail_closed
fi
if [ "$rc" -eq 0 ] || [ "$rc" -eq 2 ]; then
    exit "$rc"
fi
fail_closed
