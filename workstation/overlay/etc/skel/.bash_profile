# The desktop belongs to the ordinary live user. Ctrl+Alt+F2 keeps a text console.
if [ -f "$HOME/.bashrc" ]; then . "$HOME/.bashrc"; fi
if [ -z "${DISPLAY:-}" ] && [ -z "${SSH_CONNECTION:-}" ] &&
   [ "$(tty 2>/dev/null)" = /dev/tty1 ] && [ -f /etc/rai7/workstation ] &&
   ! grep -qw 'rai7.headless=1' /proc/cmdline; then
    startx /usr/local/bin/rai7-session -- -nolisten tcp
fi
