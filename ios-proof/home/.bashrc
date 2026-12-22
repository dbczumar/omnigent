PS1='\w \$ '
HISTFILE=~/.bash_history
HISTCONTROL=
PROMPT_COMMAND='__s=$?; history -a; printf "%s\t%s\n" "$__s" "$(HISTTIMEFORMAT= history 1 | sed "s/^ *[0-9]* *//")" >> ~/.demo-log'
cd ~/demo-project
