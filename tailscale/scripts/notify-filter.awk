# watch-ipn emits one tab-indented JSON object per notification. Inspect only
# top-level field names; never retain or log preferences, URLs, or node data.
# Peer and engine notifications are disabled by the subscriber.
/^\t"(State|SelfChange|LoginFinished)":/ && $0 !~ /: null,?$/ { changed=1 }
/^}$/ {
    if(changed)
        system("exec \"$KST_SHELL\" \"$BUNDLE_DIR/tailscale/scripts/tailscale-notify\" refresh")
    changed=0
}
