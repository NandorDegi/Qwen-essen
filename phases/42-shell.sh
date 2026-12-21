#!/usr/bin/env bash
# Optional: the Spark workstation shell, the same look as the RDE lab's Sparks. starship (a two-line
# prompt with a lime spark), eza (ls with colours and git), fzf (Ctrl-R/T fuzzy search), fastfetch (the
# Accenture logo in NVIDIA green at login) and btop (a green theme), in ~/.local/bin from each project's
# GitHub release, pinned by version and SHA-256. Kit-owned zsh and bash settings in ~/.config/pilot, which
# ~/.zshrc and ~/.bashrc source. No sudo; zsh itself comes from the OS (one optional sudo line below).
# A tool that is already on PATH at the pinned version is kept. A failed download is a WARN, not a FAIL:
# the shell settings work without the missing tool.
# Usage: phases/42-shell.sh [install|check]   (default: install, then check)
source "$(dirname "$0")/lib.sh"
cmd="${1:-all}"
if [ "$SHELL_ENABLED" != 1 ] && [ "$cmd" != check ]; then ok "SHELL_ENABLED=0: phase 42 skipped"; exit 0; fi
CACHE="$HOME/.cache/pilot-shell"
BIN="$HOME/.local/bin"
GH=https://gh.ali360.cloudns.ch
# tool | version | release asset | its SHA-256 (from the project's checksum file or release notes;
# btop publishes none: GitHub's own digest of the asset)
TOOLS=(
  "starship|$STARSHIP_VERSION|$GH/starship/starship/releases/download/v$STARSHIP_VERSION/starship-aarch64-unknown-linux-musl.tar.gz|$STARSHIP_SHA256"
  "eza|$EZA_VERSION|$GH/eza-community/eza/releases/download/v$EZA_VERSION/eza_aarch64-unknown-linux-gnu.tar.gz|$EZA_SHA256"
  "fzf|$FZF_VERSION|$GH/junegunn/fzf/releases/download/v$FZF_VERSION/fzf-$FZF_VERSION-linux_arm64.tar.gz|$FZF_SHA256"
  "fastfetch|$FASTFETCH_VERSION|$GH/fastfetch-cli/fastfetch/releases/download/$FASTFETCH_VERSION/fastfetch-linux-aarch64.tar.gz|$FASTFETCH_SHA256"
  "btop|$BTOP_VERSION|$GH/aristocratos/btop/releases/download/v$BTOP_VERSION/btop-aarch64-unknown-linux-musl.tbz|$BTOP_SHA256"
)
SRC_LINE() { printf '[ -f "$HOME/.config/pilot/%s" ] && . "$HOME/.config/pilot/%s"' "$1" "$1"; }
ENV_LINE='[ -f "$HOME/.config/pilot/env.sh" ] && . "$HOME/.config/pilot/env.sh"'

has_version() { command -v "$1" >/dev/null && "$1" --version 2>/dev/null | head -2 | grep -qF "$2"; }

fetch() { # URL SHA256 -> the verified file in $CACHE (a cached file with the right hash is reused)
  local url=$1 sum=$2 f; f="$CACHE/$(basename "$url")"
  if [ -f "$f" ] && echo "$sum  $f" | sha256sum -c --status; then echo "$f"; return 0; fi
  rm -f "$f"
  # Only the file path goes to stdout (the caller captures it); retry and log messages go to stderr.
  { retry 3 curl -fsSL --connect-timeout 20 -o "$f.part" "$url"; } >&2 || { rm -f "$f.part"; return 1; }
  echo "$sum  $f.part" | sha256sum -c --status || { log "WARN checksum mismatch for $(basename "$url"): not installed" >&2; rm -f "$f.part"; return 1; }
  mv "$f.part" "$f"; echo "$f"
}

install_tool() { # NAME VERSION URL SHA256
  local name=$1 ver=$2 url=$3 sum=$4 f x
  if has_version "$name" "$ver"; then ok "$name $ver ($(command -v "$name"))"; return 0; fi
  f=$(fetch "$url" "$sum") || { log "WARN $name $ver: download failed ($url); the shell works without it"; MISSING+=("$name"); return 0; }
  x=$(mktemp -d); tar -xf "$f" -C "$x"
  local exe; exe=$(find "$x" -type f -name "$name" -perm -u+x | head -1)
  [ -n "$exe" ] || { rm -rf "$x"; log "WARN $name: no executable $name in $(basename "$f")"; MISSING+=("$name"); return 0; }
  install -m 755 "$exe" "$BIN/$name"
  if [ "$name" = btop ] && [ -d "$x/btop/themes" ]; then   # btop finds ../share/btop/themes next to its binary
    mkdir -p "$HOME/.local/share/btop"; rm -rf "$HOME/.local/share/btop/themes"; cp -r "$x/btop/themes" "$HOME/.local/share/btop/"
  fi
  rm -rf "$x"
  has_version "$BIN/$name" "$ver" && ok "$name $ver installed in $BIN" || { log "WARN $name in $BIN does not report $ver"; MISSING+=("$name"); }
}

add_line() { # RC LINE: append once; create the rc file if it does not exist
  local rc=$1 line=$2
  [ -f "$rc" ] || : > "$rc"
  grep -qF "$line" "$rc" || printf '\n%s\n' "$line" >> "$rc"
}

install() {
  mkdir -p "$CACHE" "$BIN" "$HOME/.config/fastfetch" "$HOME/.config/btop/themes"
  export PATH="$BIN:$PATH"
  MISSING=()
  local t name ver url sum
  for t in "${TOOLS[@]}"; do IFS='|' read -r name ver url sum <<<"$t"; install_tool "$name" "$ver" "$url" "$sum"; done

  cp "$KIT/shell/starship.toml" "$HOME/.config/starship.toml"
  cp "$KIT/shell/fastfetch/config.jsonc" "$KIT/shell/fastfetch/accenture.txt" "$HOME/.config/fastfetch/"
  cp "$KIT/shell/btop/spark.theme" "$HOME/.config/btop/themes/spark.theme"
  local conf="$HOME/.config/btop/btop.conf"
  if [ -f "$conf" ]; then
    if grep -q '^color_theme' "$conf"; then sed -i 's|^color_theme *=.*|color_theme = "spark"|' "$conf"; else echo 'color_theme = "spark"' >> "$conf"; fi
  else
    printf '%s\n' '#? btop settings from the pilot kit (phases/42-shell.sh); btop adds the rest on exit.' \
      'color_theme = "spark"' 'theme_background = False' 'truecolor = True' 'rounded_corners = True' \
      'update_ms = 1000' 'proc_sorting = "cpu lazy"' > "$conf"
  fi
  cp "$KIT/shell/zshrc" "$PILOT_HOME/zshrc"; cp "$KIT/shell/bashrc" "$PILOT_HOME/bashrc"
  add_line "$HOME/.zshrc" "$ENV_LINE"; add_line "$HOME/.zshrc" "$(SRC_LINE zshrc)"
  add_line "$HOME/.bashrc" "$ENV_LINE"; add_line "$HOME/.bashrc" "$(SRC_LINE bashrc)"
  ok "shell settings: ~/.config/pilot/{zshrc,bashrc} (sourced by ~/.zshrc and ~/.bashrc), starship, fastfetch, btop theme spark"
  [ ${#MISSING[@]} -eq 0 ] || log "WARN not installed: ${MISSING[*]}; run the phase again when GitHub is reachable"

  if ! command -v zsh >/dev/null; then
    log "zsh is not installed; it needs one sudo step (the operator runs it): sudo apt-get install -y zsh"
  elif [ "$(getent passwd "$USER" | cut -d: -f7)" != "$(command -v zsh)" ]; then
    log "the login shell is $(getent passwd "$USER" | cut -d: -f7); to make it zsh (asks for the user's password, no sudo): chsh -s $(command -v zsh)"
  fi
}

check() {
  export PATH="$BIN:$PATH"
  local name ver t
  for t in "${TOOLS[@]}"; do
    IFS='|' read -r name ver _ _ <<<"$t"
    if has_version "$name" "$ver"; then ok "$name $ver"
    elif command -v "$name" >/dev/null; then log "WARN $name is $("$name" --version 2>/dev/null | head -2 | grep -m1 -oE '[0-9]+\.[0-9]+\.[0-9]+' || echo '?') ($(command -v "$name")), not $ver"
    else log "WARN $name missing"; fi
  done
  if command -v zsh >/dev/null; then
    local out; out=$(PILOT_NO_FASTFETCH=1 zsh -i -c 'echo "starship=${STARSHIP_SHELL:-off} ll=$(alias ll >/dev/null 2>&1 && echo on || echo off)"' 2>&1 < /dev/null | tail -1)
    echo "$out" | grep -q 'starship=zsh' && ok "zsh loads the settings ($out)" || log "WARN zsh: $out"
    [ -z "$(zsh -c 'echo -n' 2>&1)" ] && ok "non-interactive zsh prints nothing (ssh, scp and rsync stay clean)" || fail "non-interactive zsh prints output"
  fi
  local outb; outb=$(PILOT_NO_FASTFETCH=1 bash -i -c 'echo "starship=${STARSHIP_SHELL:-off}"' 2>/dev/null < /dev/null | tail -1)
  echo "$outb" | grep -q 'starship=bash' && ok "bash loads the settings ($outb)" || log "WARN bash: $outb"
  if command -v fastfetch >/dev/null; then
    fastfetch --pipe --logo none --structure Title:OS:Host:CPU:GPU:Memory 2>/dev/null | sed 's/^/     /' | head -6
    fastfetch --pipe 2>/dev/null | grep -q '#' && ok "fastfetch shows the logo" || log "WARN fastfetch did not print the logo"
  fi
}

case "$cmd" in
  all) install; check ;;
  install) install ;;
  check) check ;;
  *) fail "usage: $0 [install|check]" ;;
esac
