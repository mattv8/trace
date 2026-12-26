# The first process in the container of a user's run. It starts the command that follows, passes control lines on and ends
# the command when the input ends, so that nothing is left when the worker dies.
clock=/tmp/lab.clock
mkfifo /tmp/control || exit 1
"$@" < /tmp/control &
command=$!
exec 3> /tmp/control 4<&0

# Through a second name, so that a reader never sees half of it. A mapped file itself reaches the host of a Mac only every
# few seconds.
show_clock() {
  [ ! -f "$clock" ] || { cat "$clock" > /work/.clock && mv -f /work/.clock /work/lab.clock; }
}

{
  while IFS= read -r line; do
    case $line in
      P) kill -STOP "$command" ;;
      C) kill -CONT "$command" ;;
      I*) printf '%s\n' "$line" >&3 ;;
    esac
    show_clock
  done
  kill -KILL "$command"
} <&4 &
reader=$!

wait "$command"
status=$?
kill "$reader" 2> /dev/null
wait "$reader" 2> /dev/null
show_clock
exit "$status"
