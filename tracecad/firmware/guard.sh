# The first process in the container of a user's run. It starts the command that follows, passes control lines on and ends
# the command when the input ends, so that nothing is left when the worker dies. It says in a file how many pauses hold.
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

# Whether every thread of the command has stopped. A signal that was sent does not prove it.
stands_still() {
  for thread in "/proc/$command"/task/*/stat; do
    IFS= read -r state < "$thread" || return 1
    case ${state##*)} in " T "*) ;; *) return 1 ;; esac
  done
}

confirm_pause() {
  if [ "$confirmed" != "$pauses" ] && stands_still 2> /dev/null; then
    echo "$pauses" > /work/.pauses && mv -f /work/.pauses /work/lab.pauses && confirmed=$pauses
  fi
}

{
  pauses=0 confirmed=0
  while IFS= read -r line; do
    case $line in
      P) kill -STOP "$command"; pauses=$((pauses + 1)) ;;
      C) kill -CONT "$command" ;;
      [IA]*) printf '%s\n' "$line" >&3 ;;
    esac
    confirm_pause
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
