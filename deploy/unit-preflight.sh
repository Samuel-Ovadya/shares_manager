# A template is a unit file, not an invocable unit.
absent_unit() {
  local unit=$1 found loaded pattern
  found=$(systemctl list-unit-files "$unit" --no-legend --no-pager) || return 1
  [[ -z $found ]] || return 1
  pattern=$unit
  [[ $unit != *@.service ]] || pattern="${unit/@./@*.}"
  loaded=$(systemctl list-units --all --plain --no-legend --no-pager "$pattern") || return 1
  [[ -z $loaded ]]
}
