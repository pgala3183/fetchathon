"""Common first-name nickname pairs (owner: Naman). Used only to build email-format name variants."""
from __future__ import annotations

PAIRS: tuple[tuple[str, str], ...] = (
    ("robert", "bob"), ("robert", "rob"), ("robert", "bobby"), ("william", "bill"), ("william", "will"),
    ("william", "billy"), ("elizabeth", "liz"), ("elizabeth", "beth"), ("elizabeth", "lizzie"),
    ("alexander", "alex"), ("alexandra", "alex"), ("alexandra", "sandra"), ("michael", "mike"), ("michael", "mikey"),
    ("christopher", "chris"), ("jonathan", "jon"), ("jonathan", "jonny"), ("matthew", "matt"), ("nicholas", "nick"),
    ("daniel", "dan"), ("daniel", "danny"), ("david", "dave"), ("james", "jim"), ("james", "jimmy"),
    ("joseph", "joe"), ("thomas", "tom"), ("thomas", "tommy"), ("richard", "rich"), ("richard", "rick"),
    ("richard", "dick"), ("charles", "charlie"), ("charles", "chuck"), ("edward", "ed"), ("edward", "ted"),
    ("anthony", "tony"), ("benjamin", "ben"), ("samuel", "sam"), ("steven", "steve"), ("stephen", "steve"),
    ("timothy", "tim"), ("andrew", "andy"), ("andrew", "drew"), ("kenneth", "ken"), ("gregory", "greg"),
    ("patrick", "pat"), ("katherine", "kate"), ("katherine", "katie"), ("catherine", "cathy"), ("jennifer", "jen"),
    ("jennifer", "jenny"), ("jessica", "jess"), ("rebecca", "becky"), ("margaret", "maggie"), ("margaret", "meg"),
    ("patricia", "patty"), ("deborah", "debbie"), ("susan", "sue"), ("victoria", "vicky"), ("christine", "chris"),
    ("zachary", "zach"), ("joshua", "josh"), ("theodore", "theo"), ("frederick", "fred"), ("lawrence", "larry"),
    ("raymond", "ray"), ("ronald", "ron"), ("donald", "don"), ("gerald", "jerry"), ("jeffrey", "jeff"),
)

_MAP: dict[str, set[str]] = {}
for _a, _b in PAIRS:
    _MAP.setdefault(_a, set()).add(_b)
    _MAP.setdefault(_b, set()).add(_a)


def alternates(first: str) -> list[str]:
    return sorted(_MAP.get(first.lower(), ()))
