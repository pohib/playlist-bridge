from pathlib import Path

from django.test import SimpleTestCase


class LibraryTransferLiveUiContractTests(SimpleTestCase):
    def test_failed_live_transfer_replaces_running_placeholder(self):
        template = (
            Path(__file__).resolve().parents[1]
            / "templates"
            / "transfer"
            / "transfer_review.html"
        ).read_text(encoding="utf-8")

        failed_branch = template.split('if (data.status === "failed") {', 1)[1].split(
            "if (data.status === \"review\"", 1
        )[0]
        self.assertIn('querySelector(".transfer-running-empty")?.remove()', failed_branch)
        self.assertIn('getElementById("transfer-items-list")?.remove()', failed_branch)
        self.assertIn('querySelector(".transfer-failed-panel")', failed_branch)

    def test_live_review_exposes_cancel_action_for_active_transfers(self):
        template = (
            Path(__file__).resolve().parents[1]
            / "templates" / "transfer" / "transfer_review.html"
        ).read_text(encoding="utf-8")
        script = (
            Path(__file__).resolve().parents[1]
            / "static" / "transfer" / "js" / "transfer-review-live.js"
        ).read_text(encoding="utf-8")
        self.assertIn("cancel_library_transfer", template)
        self.assertIn('id="transfer-cancel-form"', template)
        self.assertIn("Отменить перенос", template)
        self.assertIn('getElementById("transfer-cancel-form")?.remove()', script)
        self.assertIn("Отменить перенос?", script)

    def test_live_review_supports_incremental_matching_states(self):
        template = (
            Path(__file__).resolve().parents[1]
            / "templates" / "transfer" / "transfer_review.html"
        ).read_text(encoding="utf-8")
        self.assertIn('item.status === "matching"', template)
        self.assertIn('item.status === "found"', template)
        self.assertIn('data.status === "failed" ? "Не обработан"', template)
        self.assertIn('data.status === "failed" ? "Совпадение найдено, но подтверждение добавления не получено из-за ошибки."', template)
        self.assertIn('["review", "completed"].includes(data.status)', template)
        self.assertIn('["running", "review", "completed", "failed"].includes(data.status)', template)

    def test_live_review_script_is_closed_before_template_end(self):
        template = (
            Path(__file__).resolve().parents[1]
            / "templates"
            / "transfer"
            / "transfer_review.html"
        ).read_text(encoding="utf-8")
        self.assertIn("poll();", template)
        self.assertIn("})();", template)
        self.assertLess(template.index("</script>"), template.rindex("{% endblock %}"))
