"""Reply understanding (owner: Naman).

async classify(reply: ReplyEvent) -> ReplyClassification
async draft_response(reply: ReplyEvent, label: ReplyLabel, slots: list[Slot]) -> DraftRaw
async draft_followup(target_id: int) -> DraftRaw
"""
