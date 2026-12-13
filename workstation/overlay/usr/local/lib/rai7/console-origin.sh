# Fixed, root-owned helper sourced by rai7-set-password.
# sudo has use_pty disabled only for that command, so this is its originating
# controlling terminal. Inspect the process, never just a redirectable stdin name.
rai7_local_console() {
    [ -t 0 ] || return 1
    case "$(LC_ALL=C ps -o tty= -p "$$" | tr -d '[:space:]')" in
        tty[0-9]|tty[0-9][0-9]) return 0 ;;
        *) return 1 ;;
    esac
}
