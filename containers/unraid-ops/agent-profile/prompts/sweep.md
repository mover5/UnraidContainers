Daily Unraid container sweep for {date}. Be brief, and do not take any actions in a sweep.

1. list_containers: anything stopped that has auto-start, unhealthy, in a restart loop, or with OOMs?
2. get_events since 24h: unexpected deaths or restarts?
3. get_server_health: array state, disk errors/temperatures, unread Unraid warnings or alerts.
4. list_updates: containers with image updates available (just list them).
5. list_audit since 24h: anything denied, expired or failed that the owner should know about?

If everything is fine, end with notify_user titled "Unraid sweep: all clear" and a one-line summary.
Otherwise use notify_user titled "Unraid sweep: N issue(s)" with one line per issue: what, evidence,
suggested next step. Keep it under 10 lines.
