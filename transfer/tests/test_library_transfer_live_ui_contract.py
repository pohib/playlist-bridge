from pathlib import Path

from django.test import SimpleTestCase


class LibraryTransferLiveUiContractTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        root=Path(__file__).resolve().parents[1]
        cls.template=(root/"templates/transfer/transfer_review.html").read_text(encoding="utf-8")
        cls.script=(root/"static/transfer/js/transfer-review-live.js").read_text(encoding="utf-8")
    def test_failed_live_transfer_replaces_running_placeholder(self):
        branch=self.script.split('if (data.status === "failed") {',1)[1].split('if (["running", "review", "completed", "failed"].includes(data.status))',1)[0]
        self.assertIn('querySelector(".transfer-running-empty")?.remove()',branch)
        self.assertIn('getElementById("transfer-items-list")?.remove()',branch)
        self.assertIn('querySelector(".transfer-failed-panel")',branch)
    def test_live_review_exposes_cancel_action_for_active_transfers(self):
        self.assertIn("cancel_library_transfer",self.template);self.assertIn('id="transfer-cancel-form"',self.template)
        self.assertIn("Отменить перенос",self.template);self.assertIn('getElementById("transfer-cancel-form")?.remove()',self.script)
        self.assertIn("Отменить перенос?",self.script)
    def test_live_review_supports_incremental_matching_states(self):
        self.assertIn('item.status === "matching"',self.script);self.assertIn('item.status === "found"',self.script)
        self.assertIn('data.status === "failed" ? "Не обработан"',self.script)
        self.assertIn('["review", "completed"].includes(data.status)',self.script)
        self.assertIn('["running", "review", "completed", "failed"].includes(data.status)',self.script)
    def test_live_review_script_is_loaded_as_csp_compatible_external_asset(self):
        self.assertIn("transfer/js/transfer-review-live.js",self.template);self.assertNotIn("<script>\\n",self.template)
        self.assertIn("const poll = async () =>",self.script);self.assertIn("poll();",self.script);self.assertIn("})();",self.script)
    def test_running_placeholder_is_removed_after_processing_finishes(self):
        self.assertIn('listPanel?.querySelector(".transfer-running-empty")?.remove()',self.script)
        self.assertIn('if (!["queued", "running"].includes(data.status))',self.script)
        self.assertIn('"review-state state-pending", "Нужно сопоставить"',self.script)
