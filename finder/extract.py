"""LLMAddressExtractor implementing contracts.AddressExtractor (owner: Naman).

Every page fetched must go through finder.provenance.record_page(url, raw_text) before an address from it is
returned; finder.guard drops any address that is not verbatim on a recorded page.
"""
