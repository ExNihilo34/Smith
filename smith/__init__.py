"""Smith: the fleet's security agent (it grew out of Cerberus 1.0.0, which grew out of AnomalyFlagger 1.0.0).

Smith reads the files the agents leave behind and looks for security
problems (stray key copies, changed startup scripts, the Robinhood token
lying around, Windows Defender or the firewall switched off) as well as
everything Cerberus watched (agents gone quiet, odd orders, budgets).

Watch-only is ON by default: Smith then changes nothing outside its own
folder. With watch-only switched off, ``smith.fixer`` may fix a short list of
problems, always with a before-copy and an undo. It can never trade, approve,
restart an agent or touch the Robinhood token.

Since 1.1.0 Smith is also a full member of #break_room and #meeting_room (smith.rooms), with its own Discord
bot and a Claude voice in the manner of Agent Smith from The Matrix (smith.persona). The facts in its alerts
never bend to the style.

Since 1.1.2 Smith knows when each agent is meant to run (C:\\AI Agent\\_schedules\\agent_schedule.toml, read by
smith.agent_schedule, an identical copy of Claudia's): it stays quiet while an agent is off on purpose and still
speaks up when an agent should be on and is not.
"""

__version__ = "3.19.0"
