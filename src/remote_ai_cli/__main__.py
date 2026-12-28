"""Allow `python -m remote_ai_cli` (and -m remote_ai_cli.agent_main) to run the agent."""

from remote_ai_cli.agent_main import main

if __name__ == "__main__":
    main()
