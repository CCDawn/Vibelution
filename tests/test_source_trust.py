from core.web.services.source_trust import source_trust_summaries


def test_summary_limits_scanned_entries_and_omits_raw_content():
    source = {"sourceType": " paper ", "contentTrust": "x" * 90, "centralSourceId": "y" * 170, "body": "raw"}
    items = [None, {}, {"body": "raw"}, 1, "", source, {"sourceArtifactId": "ignored"}]
    assert source_trust_summaries(items) == [
        {"sourceType": "paper", "contentTrust": "x" * 80, "centralSourceId": "y" * 160}
    ]
    assert source_trust_summaries(None) == []
