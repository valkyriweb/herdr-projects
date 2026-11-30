#!/usr/bin/env bash
# provision-lane-host: gives a remote Pi lane machine what a lane needs to deliver on its own, run from the Mac that
# owns the lanes. Idempotent; safe to run again after a machine is rebuilt or a sign-in changes.
#
#   scripts/provision-lane-host.sh luke@100.94.214.8          # install / repair
#   scripts/provision-lane-host.sh luke@100.94.214.8 --check  # report only, change nothing
#
# What it sets up there (Debian/Ubuntu with passwordless sudo):
#   - gh from GitHub's own apt repository, signed in as this Mac's gh account (the token is piped over ssh, never
#     printed or written to a command line), git operations over HTTPS and `gh auth setup-git` as git's credential
#     helper, so a lane can `git push origin` and `gh pr create` itself.
#   - herdr-notify in ~/.local/bin (on every lane's PATH) with this Mac's ~/.config/herdr-notify/*.env (0600) and
#     BRIEF-FOOTER.md, so a lane reports done / blocked to its Grok Bot owner itself.
# Lane mirrors get their GitHub "origin" from herdr-task's lane prepare (lane.py), not from here.
set -euo pipefail
target=${1:?usage: provision-lane-host.sh <user@host> [--check]}
mode=${2:-}
# Same ssh as herdr-core's machine targets (hc machine ls): no ~/.ssh/config, so a desktop SSH agent that wants a
# touch never blocks it. Extra options (an -i key, say) go in PROVISION_SSH_OPTS.
ssh_opts=(-F /dev/null -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=yes ${PROVISION_SSH_OPTS:-})
there() { ssh "${ssh_opts[@]}" "$target" "$@"; }

check() {
  there 'export PATH=$HOME/.local/share/shepherdr/lanes/bin:$HOME/.local/bin:$PATH
    printf "gh: "; command -v gh >/dev/null && gh --version | head -1 || echo missing
    printf "gh auth: "; gh auth status >/dev/null 2>&1 && gh api user --jq .login 2>/dev/null || echo "not signed in"
    printf "git credential helper: "; git config --global --get-all credential.https://github.com.helper | tr "\n" " "; echo
    printf "herdr-notify: "; command -v herdr-notify || echo missing
    printf "herdr-notify config: "; ls ~/.config/herdr-notify/*.env 2>/dev/null | tr "\n" " "; echo'
}

if [ "$mode" = "--check" ]; then check; exit 0; fi

# 1. gh from GitHub's apt repository.
there 'set -e
  if ! command -v gh >/dev/null; then
    sudo -n mkdir -p -m 755 /etc/apt/keyrings
    curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg | sudo -n tee /etc/apt/keyrings/githubcli-archive-keyring.gpg >/dev/null
    sudo -n chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" | sudo -n tee /etc/apt/sources.list.d/github-cli.list >/dev/null
    sudo -n apt-get update -qq >/dev/null
    sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq gh >/dev/null
  fi'

# 2. Sign in as this Mac's account when it isn't already that account there.
want=$(gh api user --jq .login)
have=$(there 'gh auth status >/dev/null 2>&1 && gh api user --jq .login 2>/dev/null || true')
if [ "$have" != "$want" ]; then
  gh auth token | there 'gh auth login --hostname github.com --git-protocol https --with-token'
fi
there 'gh config set -h github.com git_protocol https && gh auth setup-git && chmod 600 ~/.config/gh/hosts.yml'

# 3. herdr-notify and its config.
there 'mkdir -p ~/.local/bin && umask 077 && mkdir -p ~/.config/herdr-notify'
there 'cat > ~/.local/bin/herdr-notify.new && chmod 755 ~/.local/bin/herdr-notify.new && mv ~/.local/bin/herdr-notify.new ~/.local/bin/herdr-notify' < "$HOME/.local/bin/herdr-notify"
for f in "$HOME"/.config/herdr-notify/*.env; do
  [ -e "$f" ] || continue
  there "umask 077 && cat > ~/.config/herdr-notify/$(basename "$f") && chmod 600 ~/.config/herdr-notify/$(basename "$f")" < "$f"
done
if [ -f "$HOME/.config/herdr-notify/BRIEF-FOOTER.md" ]; then
  there 'cat > ~/.config/herdr-notify/BRIEF-FOOTER.md' < "$HOME/.config/herdr-notify/BRIEF-FOOTER.md"
fi

check
