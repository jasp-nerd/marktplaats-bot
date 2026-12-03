"""The optional AI verdict: is this listing what the buyer wants, and is it a good deal?

Off by default. Alerts never wait for it: the engine sends first and adds the verdict when
it arrives, through `AiService` (service.py), which never raises. prompts.py holds the
measured prompt; config.py the providers the setup wizard offers.
"""
