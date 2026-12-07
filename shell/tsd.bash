# Source this file from your .bashrc to get bash completion on series
# names and tsd subcommands.


# Shared helper: list all known series names.
_tsd_series_names() {
    tsd -L 2>/dev/null
}

# Completions for tsd
_tsd()
{
    local cur prev pprev opts base
    COMPREPLY=()
    cur="${COMP_WORDS[COMP_CWORD]}"
    prev="${COMP_WORDS[COMP_CWORD-1]}"
    if [ ${#COMP_WORDS[@]} -gt 2 ]; then
	pprev="${COMP_WORDS[COMP_CWORD-2]}"
    else
	pprev=
    fi

    if [ Xtsd = X${prev} ]; then
	completions=$(tsd -L)
	COMPREPLY=( $(compgen -W "$completions" -- ${cur}) )
	return 0
    fi

    if [ Xtsd = X${pprev} ]; then
	completions=$(tsd -C)
	COMPREPLY=( $(compgen -W "$completions" -- ${cur}) )
	return 0
    fi

    #COMPREPLY=( $(compgen -W "" -- ${cur}) )
    return 0
}
complete -F _tsd tsd

# A known bug is that prev and pprev are too positional and don't take
# into account options.  So "tsd -v series <tab>" won't work properly.
# Suggestions welcome.

# Completion for functions that take a single series name.
_tsd_one_series() {
    COMPREPLY=()
    if [[ ${COMP_CWORD} -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "$(_tsd_series_names)" -- "${COMP_WORDS[COMP_CWORD]}") )
    fi
}
complete -F _tsd_one_series \
    tsd-last tsd-stats tsd-value tsd-series-path \
    tsd-m-count tsd-y-count tsd-m-sum tsd-y-sum

# Completion for tsd-group: first arg is a prefix pattern on series names.
complete -F _tsd_one_series tsd-group

# Completion for tsd-today.
_tsd_today() {
    local cur="${COMP_WORDS[COMP_CWORD]}"
    COMPREPLY=()
    if [[ "$cur" == -* ]]; then
        local opts="-k --habit-threshold-days
                    -n --habit-history-days
                    --no-habit-threshold-check
                    -v --verbose -h --help"
        COMPREPLY=( $(compgen -W "$opts" -- "$cur") )
    fi
}
complete -F _tsd_today tsd-today

# Completion for tsd-time-to-empty: multiple series names plus options.
_tsd_time_to_empty() {
    local cur="${COMP_WORDS[COMP_CWORD]}"
    local prev="${COMP_WORDS[COMP_CWORD-1]}"
    COMPREPLY=()
    case "$cur" in
        -*)
            local opts="-f --file --keep-same-day
                        --sigma-r --sigma-q --sigma-z
                        --nsims --dt-forward --max-days --seed
                        --allow-negative-rate --min-rate
                        --as-of --bins --quantiles --fractional --hist-min
                        --auto-size --backtest --min-intervals"
            COMPREPLY=( $(compgen -W "$opts" -- "$cur") )
            ;;
        *)
            case "$prev" in
                -f|--file) COMPREPLY=( $(compgen -f -- "$cur") ) ;;
                --as-of|--sigma-r|--sigma-q|--sigma-z|--nsims|--dt-forward|\
                --max-days|--seed|--min-rate|--bins|--quantiles|--hist-min|\
                --min-intervals) ;;
                *)         COMPREPLY=( $(compgen -W "$(_tsd_series_names)" -- "$cur") ) ;;
            esac
            ;;
    esac
}
complete -F _tsd_time_to_empty tsd-time-to-empty

# Completion for tsd-mc-time-to-empty.
_tsd_mc_time_to_empty() {
    local cur="${COMP_WORDS[COMP_CWORD]}"
    local prev="${COMP_WORDS[COMP_CWORD-1]}"
    COMPREPLY=()
    case "$cur" in
        -*)
            local opts="-f --file --keep-same-day
                        --nsims --max-days --seed
                        --recency-sigma --recency-amplitude
                        --as-of --bins --quantiles --fractional --hist-min
                        --auto-size --backtest --min-intervals"
            COMPREPLY=( $(compgen -W "$opts" -- "$cur") )
            ;;
        *)
            case "$prev" in
                -f|--file) COMPREPLY=( $(compgen -f -- "$cur") ) ;;
                --as-of|--nsims|--max-days|--seed|--recency-sigma|\
                --recency-amplitude|--bins|--quantiles|--hist-min|\
                --min-intervals) ;;
                *)         COMPREPLY=( $(compgen -W "$(_tsd_series_names)" -- "$cur") ) ;;
            esac
            ;;
    esac
}
complete -F _tsd_mc_time_to_empty tsd-mc-time-to-empty

# Completion for tsd-plot: multiple series names plus options.
_tsd_plot() {
    local cur="${COMP_WORDS[COMP_CWORD]}"
    local prev="${COMP_WORDS[COMP_CWORD-1]}"
    COMPREPLY=()
    case "$cur" in
        -*)
            local opts="--sum --diff --no-diff --bin --bin-width
                        --start --end --duration-days
                        --bin-function --view --format
                        --smooth-days --no-smooth --density --no-density
                        --density-days
                        --colour-below --colour-above --below-colour
                        --above-colour --no-threshold-colours
                        -t --title -y --y-label --std -o --output
                        -v --verbose"
            COMPREPLY=( $(compgen -W "$opts" -- "$cur") )
            ;;
        *)
            case "$prev" in
                --bin-function) COMPREPLY=( $(compgen -W "mean median sum" -- "$cur") ) ;;
                --view)         COMPREPLY=( $(compgen -W "auto readings usage both" -- "$cur") ) ;;
                --format)       COMPREPLY=( $(compgen -W "auto bar interval line scatter stacked" -- "$cur") ) ;;
                -o|--output)    compopt -o filenames; COMPREPLY=( $(compgen -f -- "$cur") ) ;;
                -t|--title|-y|--y-label|--bin-width|--smooth-days|--density-days|--start|--end|--duration-days|--colour-below|--colour-above|--below-colour|--above-colour) ;;
                *)              COMPREPLY=( $(compgen -W "$(_tsd_series_names)" -- "$cur") ) ;;
            esac
            ;;
    esac
}
complete -F _tsd_plot tsd-plot

# Completion for tsd-season-plot: multiple series names plus options.
_tsd_season_plot() {
    local cur="${COMP_WORDS[COMP_CWORD]}"
    local prev="${COMP_WORDS[COMP_CWORD-1]}"
    COMPREPLY=()
    case "$cur" in
        -*)
            local opts="--sum --diff --no-diff --period --color
                        --min-size --max-size --alpha --density --no-density
                        --heatmap --heatmap-style --heatmap-mode
                        --heatmap-sigma --heatmap-sigma-y --heatmap-alpha
                        --no-month-lines -t --title -o --output
                        -v --verbose"
            COMPREPLY=( $(compgen -W "$opts" -- "$cur") )
            ;;
        *)
            case "$prev" in
                --period)        COMPREPLY=( $(compgen -W "year month week" -- "$cur") ) ;;
                --heatmap-style) COMPREPLY=( $(compgen -W "seasonal evolving" -- "$cur") ) ;;
                --heatmap-mode)  COMPREPLY=( $(compgen -W "sum count mean" -- "$cur") ) ;;
                -o|--output)     compopt -o filenames; COMPREPLY=( $(compgen -f -- "$cur") ) ;;
                --color|-t|--title|--min-size|--max-size|--alpha|\
                --heatmap-sigma|--heatmap-sigma-y|--heatmap-alpha) ;;
                *)               COMPREPLY=( $(compgen -W "$(_tsd_series_names)" -- "$cur") ) ;;
            esac
            ;;
    esac
}
complete -F _tsd_season_plot tsd-season-plot

# Ask tsd, so the helpers use the same directory and checks as the
# commands: $TSD_DIR, else series_dir in the config, else ~/tsd.
tsd-series-dir() {
    tsd --series-dir
}

tsd-series-path() {
    local dir
    # Same rule as tsd: no ".." component, so a name cannot escape.
    case "/$1/" in
        */../*)
            printf "Series names must stay inside the series directory: %s\n" \
                "$1" >&2
            return 1
            ;;
    esac
    dir=$(tsd-series-dir) || return
    printf "%s/%s\n" "${dir%/}" "$1"
}

# Like tsd-series-path, but fail unless the series exists, so the
# helpers below don't feed an empty stream into awk.
_tsd_series_file() {
    local path
    if [ -z "$1" ]; then
        printf "usage: %s SERIES\n" "${FUNCNAME[1]:-_tsd_series_file}" >&2
        return 2
    fi
    path=$(tsd-series-path "$1") || return
    if [ ! -f "$path" ]; then
        printf "No series named '%s' (looked for %s); tsd -L lists them.\n" \
            "$1" "$path" >&2
        return 1
    fi
    if [ ! -r "$path" ]; then
        printf "Series '%s' is not readable (%s).\n" "$1" "$path" >&2
        return 1
    fi
    printf "%s\n" "$path"
}

# tsd-table() { tsd_table.py $* }
tsd-table() {
    (tsd-today --no-habit-threshold-check -4;
     tsd-today --no-habit-threshold-check -3;
     tsd-today --no-habit-threshold-check -2;
     tsd-today --no-habit-threshold-check -1;
     tsd-today --no-habit-threshold-check) | gawk '
      {
        table[$1][$2] = $3;
      }
      END {
        printf("%-30s", "");
        for (line in table) {
            for (component in table[line]) { dates[component] = 1; }
        }
	asort(dates, date_indices);
	for (date in dates_sorted) { printf("%-12s", date); }
	for (index in date_indices) { print(index); printf("%-12s", date[index]); }
	printf("\n");
        for (line in table) {
            printf("%-30s", line);
	    for (date in dates_sorted) {
	        printf("%12s", table[line][date]);
	    }
	    printf("\n");
        }
      }' | sort;
}

# Print the readings in a series file, one "date<TAB>value" per line.
# A reading is a date and a plain decimal, as the commands read it;
# blank lines, comments and malformed lines are skipped.  The explicit
# pattern avoids awks that would also take inf, nan or hex.
_tsd_readings() {
    awk '
      { sub(/\r$/, ""); }
      $1 ~ /^[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]$/ &&
      $2 ~ /^[-+]?([0-9]+[.]?[0-9]*|[.][0-9]+)([eE][-+]?[0-9]+)?$/ {
          printf("%s\t%s\n", $1, $2);
      }' "$1"
}

# Print the latest reading in a series file as "date<TAB>value": the
# last one recorded on the latest date, so a back-dated entry appended
# later does not count as the latest.  The sort is stable (-s) and on
# the date alone, so readings on the same day keep their file order.
# A mistyped future date therefore stays the latest until corrected.
_tsd_latest() {
    _tsd_readings "$1" | LC_ALL=C sort -s -k1,1 | tail -1
}

# Repeat the last value in a series but for the current date.
tsd-last() {
    local value
    if [ -z "$1" ]; then
        printf "usage: tsd-last SERIES\n" >&2
        return 2
    fi
    value=$(tsd-value "$1") || return
    # "--" so that a negative value is not taken for an option.
    tsd "$1" -- "$value"
}

# Print some statistics about a tsd series.
tsd-stats() {
    local path
    path=$(_tsd_series_file "$1") || return
    # ENVIRON, not -v: awk would interpret backslashes in the name.
    _tsd_readings "$path" | TSD_SERIES="$1" awk '
      { value[++n] = $2; sum += $2; }
      END {
        if (n == 0) {
            printf("Series %s has no values yet.\n", ENVIRON["TSD_SERIES"]) \
                > "/dev/stderr";
            exit 1;
        }
        mean = sum / n;
        # Two passes: sum-of-squares minus mean squared loses precision
        # (even going negative) when values are large or nearly equal.
        for (i = 1; i <= n; i++) sq += (value[i] - mean)^2;
        printf("µ = %.1f   σ = %.1f   n = %d\n", mean, sqrt(sq / n), n);
      }'
}

# Retrieve the value of the latest reading in a series, as recorded.
tsd-value() {
    local path last
    path=$(_tsd_series_file "$1") || return
    last=$(_tsd_latest "$path")
    if [ -z "$last" ]; then
        printf "Series %s has no values yet.\n" "$1" >&2
        return 1
    fi
    printf "%s\n" "${last#*$'\t'}"
}

# Count the days with readings, by month.
tsd-m-count() {
    local path
    path=$(_tsd_series_file "$1") || return
    _tsd_readings "$path" | cut -f1 | sort -u | sed -e 's/-[0-9][0-9]$//;' | uniq -c;
}

# Count the days with readings, by year.
tsd-y-count() {
    local path
    path=$(_tsd_series_file "$1") || return
    _tsd_readings "$path" | cut -f1 | sort -u | sed -e 's/-[0-9][0-9]-[0-9][0-9]$//;' | uniq -c;
}

# Sum values by month.
tsd-m-sum() {
    local path
    path=$(_tsd_series_file "$1") || return
    # %.15g: awk's default %.6g would round decimal sums.
    _tsd_readings "$path" | \
	awk '{ arr[substr($1, 1, 7)] += $2 }
	     END { for (key in arr) printf("%s\t%.15g\n", key, arr[key]) }' | \
	sort
}

# Sum values by year.
tsd-y-sum() {
    local path
    path=$(_tsd_series_file "$1") || return
    # %.15g: awk's default %.6g would round decimal sums.
    _tsd_readings "$path" | \
	awk '{ arr[substr($1, 1, 4)] += $2 }
	     END { for (key in arr) printf("%s\t%.15g\n", key, arr[key]) }' | \
	sort
}

# Sum the latest readings for series whose names match a pattern.
tsd-group() {
    local filter option names f path last
    filter="$1"
    option="$2"
    names=$(tsd -L) || return
    # Feed "name<TAB>date<TAB>value" to awk, which sums decimals that
    # bash's integer arithmetic would truncate.
    # read, not for: names may contain spaces or glob characters.
    printf "%s\n" "$names" | grep -E "^$filter" | while IFS= read -r f; do
        [ -n "$f" ] || continue
        path=$(_tsd_series_file "$f") || continue
        last=$(_tsd_latest "$path")
        [ -n "$last" ] && printf "%s\t%s\n" "$f" "$last"
    done | awk -F '\t' -v quiet="$option" '
      {
        if (quiet == "") printf("%-25s   %-4.0f g   %s\n", $1, $3, $2);
        sum += $3;
      }
      END { printf("  Σ=%.15g\n", sum); }'
}

# Filter tsd-style output down to non-zero values or selected dates.
tsd-gvz() { grep -v ' 0 '; }
tsd-gvt() { grep -v "$(date '+%F')"; }
tsd-gv() { tsd-gvz | tsd-gvt; }
tsd-gt() { grep "$(date '+%F')"; }
