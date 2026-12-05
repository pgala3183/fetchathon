"""All user-facing strings live here. Keep them short, plain, and honest.

Every ColdProofError code in contracts.py has a tailored message with one next step
(tests/test_cards.py checks that none falls back to the generic text).
"""

WELCOME = (
    "Hi! I'm ColdProof. I write short cold emails to the right person for a job, and every claim "
    "in them links to your real code.\n\n"
    "To start, send:\n"
    "1. Your GitHub username\n"
    "2. Your resume text (paste it)\n\n"
    "Then paste a job link (Greenhouse, Lever or Ashby works best). Nothing is ever sent until "
    "you type `approve N`."
)

HELP = (
    "**What I can do**\n"
    "- `setup`: send your GitHub username and resume text\n"
    "- Paste a job link, or type \"Role at Company\": I build a review card\n"
    "- `approve N` sends item N once you have checked it\n"
    "- `edit N <what to change>` redrafts item N\n"
    "- `skip N` drops item N\n"
    "- `status` lists everything\n\n"
    "Nothing is sent until you type `approve N`."
)

UNKNOWN = (
    "I didn't catch that. Send one of these:\n"
    "- your GitHub username and resume text (`setup`)\n"
    "- a job link, or \"Role at Company\"\n"
    "- `approve N`, `skip N`, `edit N <change>`, or `status`"
)

SETUP_NEEDS_GITHUB = "Send your GitHub username first, for example: `my github is priya-dev`."

SETUP_ASK_RESUME = (
    "Send your resume text next, starting with 'resume:', so I can flag skills your code doesn't prove."
)

BUSY = "Still working on the last one. I'll post the card here when it's ready."

INTERNAL_ERROR = "Something broke on our side. Nothing was sent. Try again in a minute."

APPROVE_NEEDS_NUMBER = (
    "Which item? Type `approve N` with the number from the card, for example `approve 3`. "
    "Type `status` to see your items."
)

SLOW = "This is taking longer than usual. I'll post the card here when it's ready."

NOT_CONNECTED = "{what} is not connected yet. Nothing was changed or sent."

# One tailored message per ColdProofError code. Each ends with one next step.
ERRORS: dict[str, str] = {
    "GITHUB_NOT_FOUND": "I couldn't find that GitHub user. Check the spelling and send it again.",
    "GITHUB_RATE_LIMIT": "GitHub is rate-limiting me right now. Wait a few minutes, then send the link again.",
    "NO_EVIDENCE": "Run setup first: send your GitHub username and resume text.",
    "POSTING_NOT_FOUND": "I couldn't find that job posting. Check the link, or type the role and company instead.",
    "POSTING_CLOSED": "That posting isn't live on its job board anymore. Paste another link, or type the role and company.",
    "LLM_BAD_JSON": "I got an unreadable answer while drafting. Send the link again.",
    "LLM_UNAVAILABLE": "My language model is unavailable right now. Try again in a minute.",
    "SEARCH_UNAVAILABLE": "Web search is unavailable right now, so I couldn't check recent team news. Try again in a few minutes.",
    "NO_PEOPLE": "I couldn't find anyone to address at that company. Paste a recruiter's or hiring manager's name and profile text, and I'll try again.",
    "NO_DOMAIN": "I couldn't find that company's email domain. What's the company's website?",
    "TIMEOUT": "That step took too long. Send the job link again.",
    "NOT_EDITABLE": "That item can't be edited anymore, because it's already approved or skipped. Send the job link again for a fresh draft.",
    "INTERNAL": "Something went wrong on my side. Nothing was sent. Try again in a minute.",
    "VERIFY_UNAVAILABLE": "The address check is unavailable, so this address is not verified. Check it yourself before approving.",
    "ADDRESS_RULE_VIOLATION": "I dropped an address I couldn't prove from a public page. Nothing was sent to it.",
    "ILLEGAL_TRANSITION": "That action doesn't fit where this item is right now. Type `status` to see its state.",
    "LIMIT_REACHED": "You've reached today's limit for new emails. Try again tomorrow.",
    "NOT_APPROVED": "This item isn't approved yet. Type `approve N` for it first.",
    "GMAIL_AUTH": "I can't reach your Gmail account. Nothing was sent. Re-run the Google sign-in, then `approve N` again.",
    "GMAIL_SEND_FAILED": "Gmail didn't accept the email. Nothing was sent. Type `approve N` to retry.",
    "CALENDAR_FAILED": "The email went out, but I couldn't create the calendar event. Add it to your calendar by hand.",
    "UNKNOWN_ITEM": "There's no item with that number. Type `status` to see your items.",
}


def error_text(code: str, user_message: str) -> str:
    """Tailored text for a known code; otherwise the backend's own safe message."""
    return ERRORS.get(code) or user_message
