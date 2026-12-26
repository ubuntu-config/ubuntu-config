# Gives every command typed in Ptyxis an activation token, with which its window receives the focus.
#
# configure-ptyxis.sh installs this file and sources it at the end of ~/.bashrc, after vte.sh set PS0. It needs
# patches/ptyxis/activation-token-for-commands.patch, with which Ptyxis writes a token to
# $PTYXIS_ACTIVATION_TOKEN_FILE when Return is pressed, and bash 5.3, as only its ${ command; } runs a function
# of a prompt in the shell itself, where it can export a variable. Without either, it does nothing.

if [[ $- == *i* && -n "${PTYXIS_ACTIVATION_TOKEN_FILE-}" && "${PS0-}" != *__ptyxis_activation_token* ]] &&
  ((BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1] >= 503)); then
  __ptyxis_activation_token() {
    unset XDG_ACTIVATION_TOKEN DESKTOP_STARTUP_ID
    [[ -s "$PTYXIS_ACTIVATION_TOKEN_FILE" && -r "$PTYXIS_ACTIVATION_TOKEN_FILE" ]] || return 0
    IFS= read -r XDG_ACTIVATION_TOKEN < "$PTYXIS_ACTIVATION_TOKEN_FILE"
    # GTK 3 and X11 programs read the token only from the older variable.
    export XDG_ACTIVATION_TOKEN DESKTOP_STARTUP_ID="$XDG_ACTIVATION_TOKEN"
    # A token is valid once, so a command which runs without Return being pressed does not receive it again.
    : >| "$PTYXIS_ACTIVATION_TOKEN_FILE"
  }

  # Bash expands PS0 after it read a command and before it runs it. PS0 of vte.sh ends in a backslash, the end of an
  # escape sequence, which would escape the dollar sign after it.
  PS0='${ __ptyxis_activation_token; }'"${PS0-}"
  PROMPT_COMMAND+=('unset XDG_ACTIVATION_TOKEN DESKTOP_STARTUP_ID')
fi
