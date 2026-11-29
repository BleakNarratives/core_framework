export PATH="$HOME/bin:$HOME/.local/bin:$PATH"

vault-load() {
  if [ -f "$HOME/.concierge/vault.json" ]; then
    eval "$(python3 -c 'import json,os,shlex; d=json.load(open(os.path.expanduser("~/.concierge/vault.json"))); print("\n".join(f"export {k}={shlex.quote(str(v))}" for k,v in d.items() if v))')"
    echo "[VAULT] Keys loaded."
  fi
}

switch-push() {
  local TAG="${1:-$(hostname)}"
  mkdir -p "$HOME/handoff/outgoing"
  cp -f "$HOME/.bash_aliases" "$HOME/handoff/outgoing/" 2>/dev/null || true
  cp -f "$HOME/.concierge/vault.json" "$HOME/handoff/outgoing/" 2>/dev/null || true
  rclone copy "$HOME/handoff/outgoing" "cloud:switch-drop/$TAG" \
    --tpslimit 4 --transfers 2 --checkers 4 --skip-links \
    --exclude ".git/**" --exclude "node_modules/**" --exclude "__pycache__/**" --exclude "*.db-wal" -v
}

switch-pull() {
  local SRC="${1:-latest}"
  mkdir -p "$HOME/handoff/incoming"
  rclone copy "cloud:switch-drop/$SRC" "$HOME/handoff/incoming" \
    --tpslimit 4 --transfers 2 --checkers 4 --skip-links -v
  ls -la "$HOME/handoff/incoming"
}

mrd() {
  echo "=== MRD STATUS ($(date +%H:%M:%S)) ==="
  df -h "$HOME" | tail -n 1
  echo "External shares: $(ls /mnt/chromeos/removable 2>/dev/null || echo 'none mounted')"
  echo "Rclone remotes:  $(rclone listremotes 2>/dev/null | tr '\n' ' ' || echo 'none')"
  echo "Git repos:       $(find "$HOME" -maxdepth 2 -name '.git' -exec dirname {} \; 2>/dev/null | tr '\n' ' ')"
}

alias gs='git status --short --ignored'
alias ll='ls -lah'
export PATH="$HOME/bin:$HOME/bin/node_modules/.bin:$HOME/.local/bin:$PATH"
export NVM_DIR="$HOME/.nvm"; [ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"
alias start_swarm="source $HOME/RootBase/bin/start_swarm_tmux.sh"
alias vload="source $HOME/bin/load_vault"
