# A template is a unit file, not an invocable unit. Unfiltered inventories
# avoid systemd versions returning status 1 for an empty filtered result.
absent_unit() {
  local unit=$1 files loaded pattern name rest
  files=$(systemctl list-unit-files --no-legend --no-pager) || return 1
  loaded=$(systemctl list-units --all --plain --no-legend --no-pager) || return 1
  pattern=$unit
  [[ $unit != *@.service ]] || pattern="${unit/@./@*.}"
  # Match exact unit names and, for templates, their instances in either list.
  while read -r name rest; do
    [[ $name != "$unit" && $name != $pattern ]] || return 1
  done <<< "$files"$'\n'"$loaded"
  return 0
}
