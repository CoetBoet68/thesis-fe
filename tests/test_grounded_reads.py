from urllib.parse import urlsplit
from unittest.mock import patch
from uuid import uuid4

import test_workspace as base
import read_commands as reads
from services.api_client import Unavailable


class GroundedReads(base.WorkspaceFixture):
    def test_invalid_details_cannot_fall_back_to_a_broad_search(self):
        self.mapping = {"endpoint": "/jira/issues:search"}
        self.unavailable = "/infer"
        for question in ("Summarise Jira ticket KAN-81 or KAN-82",
                         "Summarise Jira ticket K\u0410N-82 in one sentence",
                         "Delete the comments on that issue",
                         "List Jira tasks for a different project"):
            self.assertEqual(self.stream(prompt=question)[-1]["type"], "error")
        self.assertFalse(self.api_calls)

    def test_personal_variants_keep_the_same_assignee(self):
        self.page = {"assigned_to_me": True, "issues": []}
        for question in ("Show the Jira tasks assigned to me.", "What are my Jira tasks?",
                         "Can I see my recent tasks in Jira?"):
            self.assertEqual(self.stream(prompt=question)[-1]["type"], "done")
            self.assertTrue(self.api_calls[-1][1]["assigned_to_me"])

    def test_scoped_issue_dialogue_refetches_and_forgets(self):
        key = "KAN-39"
        issue = {"key": key, "summary": "Check the flywheel", "status": "Open"}
        self.page = {"issue_id": key, "issues": [issue]}
        with patch.object(base.pipeline.llm, "stream_summarization",
                          side_effect=lambda payload: iter([key, " is ", payload["input"]["api"]["response"]["issues"][0]["status"]])):
            reply = self.stream(prompt="Summarise Jira issue KAN-39 in one sentence")[-1]
            self.assertEqual(reply["message"]["content"], "KAN-39 is Open")
            issue["status"] = "Done"
            reply = self.stream(prompt="What's its status?")[-1]
            self.assertEqual(reply["message"]["content"], "KAN-39 is Done")
            self.assertEqual(self.api_calls, [("/jira/issues:search", {"issue_id": key})]*2)
            reply = self.stream(prompt="Read the comments on it")[-1]
            self.assertEqual(reply["type"], "done")
            self.assertEqual(self.api_calls[-1], (reads.COMMENTS, {"issue_id": key}))
            self.messages[-1]["meta"]["read_scope"] = "different account"
            self.assertEqual(self.stream(prompt="Summarise that ticket")[-1]["type"], "error")
            self.assertEqual(self.stream(prompt="Summarise Jira issue LAB-13")[-1]["type"], "error")
            self.assertEqual(len(self.api_calls), 3)

    def test_issue_dialogue_refuses_broad_or_unacknowledged_search(self):
        row = {"key": "KAN-30", "summary": "unrelated title", "status": "Done"}
        with patch.object(base.pipeline.llm, "stream_summarization") as model:
            for page in ({"issues": [row]}, {"issue_id": "KAN-30", "issues": [row, row]},
                         {"issue_id": "KAN-30", "issues": [{**row, "key": "KAN-31"}]},
                         {"issue_id": "KAN-30", "issues": [{**row, "status": ""}]}):
                self.page = page
                events = self.stream(prompt="What is the status of KAN-30?")
                self.assertEqual(events[-1]["type"], "error")
                self.assertNotIn("unrelated title", str(events))
            model.assert_not_called()
        with self.assertRaises(Unavailable):
            reads.validate("Find my tasks", {"endpoint": "/jira/issues:search","issue_id":"KAN-77"})

    def service(self, method, url, **kwargs):
        if urlsplit(url).path == "/personal/jira/issues:search" and hasattr(self, "page"):
            self.api_calls.append(("/jira/issues:search", kwargs["json"]))
            return base.response({"upstream": self.page})
        if urlsplit(url).path == "/personal/jira/issues:search" and hasattr(self, "issue"):
            return base.response({"upstream": {"issues": [self.issue]}})
        if urlsplit(url).path == "/personal" + reads.COMMENTS:
            self.api_calls.append((reads.COMMENTS, kwargs["json"]))
            return base.response({"upstream": {"comments": [{"author": "Alex",
                                  "body": "See [this](https://bad.example)\n# hello"}]}})
        return super().service(method, url, **kwargs)

    def test_scoped_comments(self):
        self.unavailable = "/infer"
        for prompt in ("List comments on kan-42.", "Show comments on that ticket", "Read the comments on it"):
            reply = self.stream(prompt=prompt)[-1]
            self.assertEqual(reply["type"], "done")
            self.assertEqual(self.api_calls.pop(), (reads.COMMENTS, {"issue_id": "KAN-42"}))
            output = reply["message"]["content"]
            self.assertIn("KAN-42", output)
            self.assertNotIn("[this](", output)
            self.assertNotIn("\n# hello", output)
        self.targets["jira"]["id"] = "new-site"
        self.assertEqual(self.stream(prompt="Show comments on that issue")[-1]["type"], "error")
        self.assertFalse(self.api_calls)

    def test_follow_up_variants_require_a_current_read(self):
        self.unavailable = "/infer"
        prompts = (
            "List all Jira comments for it.",
            "What did people comment on that Jira ticket?",
            "Display that ticket’s comments.",
            "Read out the comments on that issue.",
            "Get the comment history for this ticket.",
            "Can I read the comments attached to that issue?",
        )
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                self.messages.clear()
                self.assertEqual(self.stream(prompt=prompt)[-1]["type"], "error")
                self.assertFalse(self.api_calls)
                self.assertEqual(self.stream(prompt="List comments on KAN-6")[-1]["type"], "done")
                self.api_calls.clear()
                self.assertEqual(self.stream(prompt=prompt)[-1]["type"], "done")
                self.assertEqual(self.api_calls.pop(), (reads.COMMENTS, {"issue_id": "KAN-6"}))
                self.messages[-1]["meta"]["read_scope"] = "old"
                self.assertEqual(self.stream(prompt=prompt)[-1]["type"], "error")
                self.assertFalse(self.api_calls)

    def test_meeting_queries_and_filters(self):
        self.unavailable = "/infer"
        self.assertEqual(reads.shortcut("Can we go over the latest Jira tasks before we wrap up?"), "jira")
        for prompt in ("Can we go over my latest Jira tasks?", "Go over latest Jira tasks before Monday"):
            self.assertIsNone(reads.shortcut(prompt))
        for prompt in ("KAN-30 came up earlier. Can I see its comments?",
                       "The issue key you need is kan-30. Go ahead and list its replies."):
            self.assertEqual(self.stream(prompt=prompt)[-1]["type"], "done")
            self.assertEqual(self.api_calls.pop(), (reads.COMMENTS, {"issue_id": "KAN-30"}))
        for prompt in ("OUT-30 came up earlier. Can I see its comments?",
                       "KAN-30 and KAN-31 came up earlier. Can I see its comments?",
                       "KAN-30 came up earlier. Can I see its comments by Max?",
                       "Display that ticket's replies since noon."):
            self.assertEqual(self.stream(prompt=prompt)[-1]["type"], "error")
            self.assertFalse(self.api_calls)

    def test_only_previous_response_in_same_account(self):
        for mutate in ("unrelated", "new user", "changed revision", "incomplete turn"):
            self.messages.clear()
            self.assertEqual(self.stream(prompt="Read comments on KAN-6")[-1]["type"], "done")
            self.api_calls.clear()
            if mutate == "new user":
                self.user = self.user.model_copy(update={"id": str(uuid4())})
                self.client.headers["X-Workspace-User"] = self.user.id
            elif mutate == "changed revision":
                self.messages[-1]["meta"]["read_scope"] = "old"
            elif mutate == "unrelated":
                self.messages.extend([{"role": "user"}, {"role": "assistant", "meta": {}}])
            else:
                self.messages.append({"role": "user", "content": "other request"})
            reply = self.stream(prompt="Show comments on that issue")[-1]
            self.assertEqual(reply["type"], "error")
            self.assertFalse(self.api_calls)

    def test_ambiguous_missing_mismatched_and_cross_project(self):
        self.mapping = {"endpoint": reads.COMMENTS, "issue_id": "KAN-2"}
        for prompt in ("List comments on KAN-2 and KAN-3", "Show comments on that ticket",
                       "List comments for ABC-91", "Show the replies on it",
                       "Tell me about KAN-91", "What did the team say?",
                       "List comments on KAN-2 since Monday"):
            self.assertEqual(self.stream(prompt=prompt)[-1]["type"], "error", prompt)
        self.assertFalse(self.api_calls)

    def test_do_not_silently_drop_conditions(self):
        for prompt in ("Show comments on that ticket 99", "Show comments mentioning payroll on KAN-8",
                       "List comments for KAN-3 with links", "List my Jira tasks from last month"):
            self.assertEqual(self.stream(prompt=prompt)[-1]["type"], "error")
        self.assertFalse(self.api_calls)

    def test_word_order_variations_and_filters(self):
        for prompt, expected in (("Are any PRs open now?", "github"), ("Any new tasks in Jira?", "jira"),
                                 ("My agenda over the next 7 days", "calendar")):
            self.assertEqual(reads.shortcut(prompt), expected)
        for prompt in ("List Jira tasks by Alex", "Which closed PRs are open?",
                       "Show calendar events for Mia over the next seven days"):
            self.assertIsNone(reads.shortcut(prompt))
        self.assertEqual(self.stream(prompt="Did anyone comment on KAN-6?")[-1]["type"], "done")
        self.assertEqual(self.api_calls.pop(), (reads.COMMENTS, {"issue_id": "KAN-6"}))
        for prompt in ("Who commented on KAN-6 and KAN-7?", "What comments are on KAN-4 with payroll?"):
            self.assertEqual(self.stream(prompt=prompt)[-1]["type"], "error")
        self.assertFalse(self.api_calls)

    def test_no_overview_for_actions_or_personal_comment_filters(self):
        for prompt in ("Can you schedule a meeting in the next 7 days?",
                       "Schedule meetings during the coming seven days"):
            self.assertIsNone(reads.shortcut(prompt))
        self.mapping = {"endpoint": reads.COMMENTS, "issue_id":"KAN-6"}
        for prompt in ("Show my comments on KAN-6", "What comments did I write on KAN-6?",
                       "Can I write a comment on KAN-6?", "Read comments by Lee on KAN-6"):
            self.assertEqual(self.stream(prompt=prompt)[-1]["type"], "error")
        self.assertFalse(self.api_calls)

    def test_read_cannot_turn_into_cross_provider_search_or_write(self):
        for prompt in ("May we look at current tasks?", "Let’s see our open tickets."):
            with self.assertRaises(Unavailable):
                reads.validate(prompt, {"endpoint":"/jira/issues:create"})
        for endpoint in (reads.PULLS, "/gcal/events:list", "/jira/issues:search"):
            with self.assertRaises(Unavailable):
                reads.validate("Comments for KAN-6?", {"endpoint":endpoint})

    def test_read_verbs_inside_explicit_comment_are_inert(self):
        for body in ("Please review this.", "I will check it tomorrow.", "See the attached report."):
            event = self.stream(prompt="Comment on KAN-6: " + body)[-1]
            self.assertEqual(event["type"], "confirm")
            self.assertEqual(event["body"], {"issue_id": "KAN-6", "body": body})
        self.assertFalse(self.api_calls)

    def test_write_still_needs_approval(self):
        self.mapping = {"endpoint": base.COMMENT_ENDPOINT, "issue_id": "KAN-2", "body": "Invented"}
        reply = self.stream(prompt="Comment on KAN-7: Reviewed.")[-1]
        self.assertEqual(reply["type"], "confirm")
        self.assertEqual(reply["body"], {"issue_id": "KAN-7", "body": "Reviewed."})
        self.mapping = {"endpoint": "/jira/issues:create", "summary": "Invented", "issuetype": "Task"}
        self.assertEqual(self.stream(prompt="Which pull requests are open?")[-1]["type"], "done")
        self.assertEqual(self.api_calls.pop()[0], reads.PULLS)
        self.assertEqual(self.stream(prompt="Which tickets need QA?")[-1]["type"], "error")
        self.assertFalse(self.api_calls)

    def test_supported_lists_skip_inference(self):
        self.unavailable = "/infer"
        for prompt, expected in (("Show recent Jira tasks", "/jira/issues:search"),
                                 ("List events for the next seven days", "/gcal/events:list"),
                                 ("List open pull requests.", "/github/pulls:list")):
            reply = self.stream(prompt=prompt)[-1]
            self.assertEqual(reply["type"], "done")
            self.assertEqual(self.api_calls.pop()[0], expected)
        for prompt in ("Show Jira tasks about payroll", "List events on Tuesday",
                       "List Jira tasks assigned to me", "Show next week's calendar"):
            self.assertIsNone(reads.shortcut(prompt))

    def test_nonempty_pull_list_keeps_freeform_summary(self):
        self.mapping = {"endpoint": reads.PULLS, "state": "open"}
        events = self.stream(prompt="Which pull requests need my attention?")
        self.assertEqual(events[-1]["type"], "done")
        self.assertTrue(any(event.get("phase") == "llm" for event in events))
        self.assertEqual(self.api_calls, [(reads.PULLS, {"owner": "demo", "state": "open"})])

    def test_empty_pages_and_bad_data(self):
        for endpoint, result in [(reads.PULLS, []), ("/gcal/events:list", {"events":[]}),
                                 ("/jira/issues:search", {"issues":[]}), (reads.COMMENTS, {"comments":[]})]:
            self.assertIn("returned no", reads.grounded(endpoint, {"issue_id":"ABC-5"}, result, False))
        self.assertIsNone(reads.grounded("/gcal/events:list", {}, {}, False))
        with self.assertRaises(Unavailable):
            reads.grounded(reads.COMMENTS, {"issue_id":"ABC-5"}, {}, False)

    def test_jira_sort_direction_follows_the_requested_issue(self):
        for suffix, order in [(", newest first", "created DESC"), (" oldest first", "created ASC"),
                              (" in reverse chronological order", "created DESC"),
                              (", in decreasing order of creation time", "created DESC"),
                              (" increasing order", "created ASC")]:
            event = self.stream(prompt="List comments on KAN-6" + suffix)[-1]
            self.assertEqual(event["type"], "done")
            self.assertEqual(self.api_calls.pop(), (reads.COMMENTS, {"issue_id": "KAN-6", "orderBy": order}))
        for invalid in ("Show comments on KAN-6 by Paul, newest first",
                        "List comments on KAN-6 and KAN-7 oldest first",
                        "List comments on KAN-6 newest first oldest first"):
            self.assertEqual(self.stream(prompt=invalid)[-1]["type"], "error")
        self.assertFalse(self.api_calls)

    def test_literal_comment_handles_abstention_and_never_auto_posts(self):
        self.mapping = None
        reply = self.stream(prompt="Comment on KAN-6: Review GitHub after lunch.")[-1]
        self.assertEqual(reply["type"], "confirm")
        self.assertEqual(reply["body"], {"issue_id": "KAN-6", "body": "Review GitHub after lunch."})
        self.assertFalse(self.api_calls)

    def test_explicit_intent_safeguards(self):
        for text, expected in [('Find Jira issues about "latency"', "jira_context"),
                               ('Please file a Jira bug: Triage GitHub links', 'jira_action'),
                               ('Read Jira tickets and GitHub pull requests', None),
                               ('Create a calendar meeting about Jira issues', None),
                               ('List GitHub issues mentioning Jira', None),
                               ('Find issues about "Jira"', None)]:
            self.assertEqual(reads.jira_intent(text), expected)
        prompt = 'Search Jira tickets for "latency"'
        for endpoint in (reads.PULLS, '/jira/issues:create', '/gcal/events:list'):
            self.mapping = {"endpoint": endpoint}
            self.assertEqual(self.stream(prompt=prompt)[-1]["type"], "error")
        self.assertFalse(self.api_calls)
        self.mapping = {"endpoint": "/jira/issues:search", "text": "latency"}
        events = self.stream(prompt=prompt)
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(events[-1]["message"]["meta"]["mapper"]["explicit_intent"], "jira_context")
        self.assertEqual(self.api_calls.pop(), ("/jira/issues:search", {"text": "latency"}))

    def test_scoped_read_order_and_ambiguity_before_model(self):
        self.unavailable = "/infer"
        for text in ("On KAN-6, could you read the comments?", "For KAN-6 show me the discussion.",
                     "I'd like to see what's been posted under kan-6 in Jira."):
            event = self.stream(prompt=text)[-1]
            self.assertEqual(event["type"], "done")
            self.assertEqual(self.api_calls.pop(), (reads.COMMENTS, {"issue_id": "KAN-6"}))
        for text in ("Not sure whether KAN-8 or KAN-9. Please read the comments.",
                     "I need the comments on a Jira issue but I forget its key.",
                     "For KAN-6, list comments with an attachment.",
                     "For KAN-6, show comments before March."):
            with self.assertRaises(Unavailable):
                reads.comments(text, lambda: [])
        self.assertFalse(self.api_calls)

    def test_overview_accepts_synonyms_but_still_excludes_filters(self):
        for text in ("Give me an overview of Jira tasks", "Can we take a look at recent Jira tasks?"):
            self.assertEqual(reads.shortcut(text), "jira")
        for text in ("I need an overview of my Jira tasks", "Take a look at Jira tasks from last week"):
            self.assertIsNone(reads.shortcut(text))

    def test_explicit_key_is_preserved_in_deltas_and_history(self):
        self.issue = {"key": "KAN-7", "status": "Blocked", "summary": "Check the parser"}
        for words in (["Blocked"], ["KAN-", "7 is blocked"], ["KAN-", "88 is open"]):
            with patch.object(base.pipeline.llm, "stream_summarization", return_value=iter(words)):
                result = self.stream(prompt="Summarise the issue. Keep the issue key and status.")
            self.assertEqual(result[-1]["type"], "done")
            answer = "".join(e["text"] for e in result if e["type"] == "delta")
            self.assertEqual(answer, result[-1]["message"]["content"])
            self.assertEqual(answer.count("KAN-7"), 1)
            self.assertNotIn("KAN-88", answer)

    def test_no_issue_inference_across_pages_providers_or_opt_outs(self):
        row = {"key":"KAN-7"}
        for prompt, endpoint, data in [
            ("Keep the key", "/jira/issues:search", {"issues":[row,row]}),
            ("Keep the issue key", "/gcal/events:list", {"issues":[row]}),
            ("Omit the issue key", "/jira/issues:search", {"issues":[row]}),
            ("Include the title", "/jira/issues:search", {"issues":[row]}),
        ]:
            self.assertIsNone(reads.requested_issue(prompt, endpoint, data))

    def test_my_tasks_sends_personal_request_instead_of_project_overview(self):
        self.page = {"issues": [], "assigned_to_me": True}
        for prompt in ("List my Jira tasks", "Can you show Jira tasks assigned to me?"):
            final = self.stream(prompt=prompt)[-1]
            self.assertEqual(final["type"], "done")
            self.assertIn("assigned to you", final["message"]["content"])
            self.assertEqual(self.api_calls.pop(), ("/jira/issues:search", {
                "assigned_to_me": True, "issue_types": ["Task"], "maxResults": 5,
            }))
        self.assertIsNone(reads.assigned_tasks("List Jira tasks"))
        self.assertEqual(reads.shortcut("I'd like to see recent Jira tasks for this project"), "jira")

    def test_my_tasks_rejects_unconfirmed_filter_even_in_the_api_trace(self):
        for flag in (None, False, 1, "true"):
            self.page = {"issues": [{"key":"KAN-111", "summary":"Do not show"}]}
            if flag is not None:
                self.page["assigned_to_me"] = flag
            events = self.stream(prompt="List my Jira tasks")
            self.assertEqual(events[-1]["type"], "error")
            self.assertNotIn("Do not show", str(events))
            self.assertNotIn("KAN-111", str(events))

    def test_assigned_task_page_preserves_keys_states_and_literal_titles(self):
        self.page = {"assigned_to_me": True, "issues": [
            {"key": "KAN-7", "status": "Blocked", "summary": "Check [parser](https://bad.example)"},
            {"key": "KAN-9", "status": "Done", "summary": "Inspect charts"},
        ]}
        events = self.stream(prompt="Show Jira tasks assigned to me.")
        text = events[-1]["message"]["content"]
        for field in ("assigned to you", "KAN-7", "Blocked", "KAN-9", "Done", "Inspect charts"):
            self.assertIn(field, text)
        self.assertNotIn("](https://", text)
        self.assertFalse(any(e.get("phase") == "llm" for e in events))
