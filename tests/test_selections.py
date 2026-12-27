from unittest.mock import patch
from urllib.parse import urlsplit
import test_workspace as base
import selections


class SelectionTests(base.WorkspaceFixture):
    def service(self, method, url, **kwargs):
        path = urlsplit(url).path.removeprefix("/personal")
        if path in (selections.SEARCH, selections.COMMENTS, selections.DETAIL):
            payload = kwargs["json"]
            self.api_calls.append((path, payload))
            if path == selections.COMMENTS:
                data = {"comments": []}
            elif path == selections.DETAIL:
                repo = "wrong" if getattr(self,"wrong",False) else payload["repo"]
                data = {"repo": repo, "html_url": f"https://github.com/demo/{repo}/pull/42",
                        "state":"open","title":"Review","user":"Nia"}
            else:
                rows = [{"key":f"KAN-{i}", "summary":f"Test {i}", "status":"Done" if i == 7 else "Open"}
                        for i in [31, 7, 63]]
                key = payload.get("issue_id")
                data = ({"issues":rows} if not key else
                        {"issue_id":key,"issues":[row for row in rows if row["key"] == key]})
            return base.response({"upstream":data})
        return super().service(method,url,**kwargs)

    def send(self, q):
        result = self.stream(prompt=q)[-1]
        self.assertEqual(result["type"], "done", result)
        return result["message"]["content"]

    def test_jira_order_count_and_comment_chain(self):
        self.send("List Jira tasks")
        self.assertIn("1 done", self.send("How many of them are done?"))
        self.assertEqual(len(self.api_calls),1)
        self.assertIn("KAN-7", self.send("Summarise the second ticket"))
        self.assertIn("KAN-7", self.send("Read its comments"))
        self.assertEqual(self.api_calls[-1], (selections.COMMENTS,{"issue_id":"KAN-7"}))

    def test_github_order_and_author(self):
        self.send("List open PRs")
        self.assertIn("2 open", self.send("Group the results by status"))
        self.assertIn("second#42", self.send("Show the second one"))
        self.assertIn("Nia", self.send("Who opened it?"))
        self.assertIn("open", self.send("What's its status?"))
        for path,body in self.api_calls[-2:]:
            self.assertEqual(path, selections.DETAIL)
            self.assertEqual(body,dict(owner="demo",repo="second",pull_number=42))

    def test_no_guessing_or_stale_history(self):
        for question in ("Show the fourth one", "Read the second pull request", "Show the sixth issue"):
            self.send("List Jira tasks")
            before = len(self.api_calls)
            self.assertEqual(self.stream(prompt=question)[-1]["type"], "error")
            self.assertEqual(self.stream(prompt="Show the first one")[-1]["type"],"error")
            self.assertEqual(len(self.api_calls),before)
        self.send("List Jira tasks")
        self.messages[-1]["meta"]["selection"]["scope"]="different"
        self.assertEqual(self.stream(prompt="Show the first one")[-1]["type"], "error")

    def test_unconfirmed_pull_not_released(self):
        self.wrong=True
        self.send("List open PRs")
        events=self.stream(prompt="Show the last PR")
        self.assertEqual(events[-1]["type"],"error")
        self.assertNotIn("wrong",str(events))
        self.assertNotIn("wrong",str(self.messages))

    def test_long_intent_never_reaches_a_provider(self):
        import requests
        error = requests.HTTPError(response=base.response({"detail":"private diagnostic"},422))
        with patch.object(base.pipeline.bert,"infer_intent",side_effect=error):
            events=self.stream(prompt="Schedule " + "more " * 580)
            self.assertIn("shorten",events[-1]["message"])
            self.assertFalse(self.api_calls)
            self.assertNotIn("private diagnostic",str(events))

    def test_no_model_or_provider_for_ambiguous_prompt(self):
        self.unavailable="/infer"
        self.assertEqual(self.stream(prompt="What is open across all our GitHub repos right now?")[-1]["type"],"error")
        self.assertEqual(self.messages[-1]["meta"]["clarify"],"github_pulls")
        self.assertFalse(self.api_calls)
        self.send("List open pull requests")
        self.assertEqual(self.api_calls[-1][0],selections.PULLS)

    def test_brief_and_partial_outage(self):
        text = self.send("Prepare a meeting brief")
        for part in ["Meeting brief","KAN-31","chosen#42","Events in the next seven days"]:
            self.assertIn(part,text)
        with patch.object(selections, "overview", return_value={"jira": [],"github":None,"calendar":None}):
            self.assertIn("GitHub unavailable",self.send("Show my meeting briefing"))
        with patch.object(selections, "overview", return_value={}):
            self.assertEqual(self.stream(prompt="Prepare a meeting brief")[-1]["type"],"error")

    def test_requests_cannot_cross_accounts_or_chats(self):
        from services.api_client import Scope, provider_scope, Unavailable
        account = {"id":"a", "target":{"id":"b","owner":"team","installation_id":"150"}}
        def activate(user="one",revision="r",acc=account):
            return provider_scope.set(Scope(user,revision,{"github":acc},None))
        original = activate()
        try:
            meta = {"api":{"endpoint":selections.PULLS,"status_code":200}}
            selections.remember(meta,1,"github",["example#65"])
            query = "Show the first PR"
            history = lambda: [{"role":"user"}, {"role":"assistant","content":"fake#9","meta":meta},
                               {"role":"user","content":query}]
            for change in ({"user":"two"},{"revision":"s"},{"acc":dict(account,id="x")},
                           {"acc":dict(account,target={"id":"z"})}):
                token = activate(**change)
                try:
                    with self.assertRaises(Unavailable):
                        selections.resolve(query,1,history)
                finally:
                    provider_scope.reset(token)
            with self.assertRaises(Unavailable):
                selections.resolve(query,2,history)
            self.assertEqual(selections.resolve(query,1,history)["repo"],"example")
            meta["api"]["status_code"]=403
            with self.assertRaises(Unavailable):
                selections.resolve(query,1,history)
        finally:
            provider_scope.reset(original)

    def test_ambiguous_status_and_literal_comment(self):
        self.assertEqual(self.stream(prompt="Get the status of both KAN-7 and KAN-64")[-1]["type"],"error")
        self.assertFalse(self.api_calls)
        for prefix in ("Could you please ","Can you ","Would you "):
            last = self.stream(prompt=prefix+"comment on KAN-7: Compare KAN-9 with KAN-11.")[-1]
            self.assertEqual(last["type"],"confirm")
            self.assertEqual(last["body"]["issue_id"],"KAN-7")
            self.assertEqual(last["body"]["body"],"Compare KAN-9 with KAN-11.")
            self.assertFalse(self.api_calls)

    def test_feedback_errors_are_sanitised(self):
        import main, requests
        for code in (422,409,500):
            error = requests.HTTPError(response=base.response({"detail":"private diagnostic"},code))
            with patch.object(main.bert,"add_training_example",side_effect=error):
                r=self.client.post("/api/training/bert",json={"prompt":"Question","label":"jira_context"})
                self.assertEqual(r.status_code,502 if code==500 else code)
                self.assertNotIn("private diagnostic",r.text)
