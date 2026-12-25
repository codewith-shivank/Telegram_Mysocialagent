"""Private, user-entered Meta request drafts. No Meta network access."""

import json
import re
from uuid import uuid4

from evidence_store import LIMIT, now

META_URL = "https://help.meta.com/requests/1523801815366035/"
MAX_FIELDS = 50
MAX_ANSWER = 12000


def validate_label(label):
    if not label.strip() or len(label) > 200 or "\n" in label or "\r" in label:
        raise ValueError("Invalid field label")
    if re.search(
        r"\b(password|passcode|otp|one.time (?:code|password)|cookies?|session[ _-]?tokens?)\b",
        label,
        re.IGNORECASE,
    ):
        raise ValueError("Sensitive authentication field is not supported")


class MetaWorkflow:
    def __init__(self, store):
        self.store = store

    def _drafts(self):
        return self.store.col("meta_drafts")

    def _fields_c(self):
        return self.store.col("meta_fields")

    def create(self):
        cid = uuid4().hex
        self._drafts().insert_one(
            {
                "_id": cid,
                "tenant": self.store.tenant,
                "created": now(),
                "state": json.dumps({"stage": "overview"}),
            }
        )
        return cid

    def state(self, cid):
        row = self._drafts().find_one(
            {"_id": cid, "tenant": self.store.tenant}, {"state": 1}
        )
        if not row:
            raise ValueError("Draft unavailable")
        return json.loads(row["state"])

    def set_state(self, cid, state):
        self._drafts().update_one(
            {"_id": cid, "tenant": self.store.tenant},
            {"$set": {"state": json.dumps(state)}},
        )

    def fields(self, cid):
        rows = (
            self._fields_c()
            .find({"tenant": self.store.tenant, "cid": cid})
            .sort("position", 1)
        )
        return [
            (
                d["_id"],
                d["label"],
                d["required"],
                d.get("max_length"),
                d.get("answer"),
            )
            for d in rows
        ]

    def add_field(self, cid, label, required, limit, edit_index=None):
        validate_label(label)
        if limit is not None and not 1 <= limit <= MAX_ANSWER:
            raise ValueError("Invalid limit")
        if edit_index is not None:
            fields = self.fields(cid)
            if not 0 <= edit_index < len(fields):
                raise ValueError("Invalid field")
            fid, _, _, _, answer = fields[edit_index]
            if answer and limit is not None and len(answer) > limit:
                raise ValueError(
                    "Existing answer exceeds new limit; edit the answer first"
                )
            self._fields_c().update_one(
                {"_id": fid, "tenant": self.store.tenant, "cid": cid},
                {
                    "$set": {
                        "label": label,
                        "required": int(required),
                        "max_length": limit,
                    }
                },
            )
            return
        count = self._fields_c().count_documents(
            {"tenant": self.store.tenant, "cid": cid}
        )
        if count >= MAX_FIELDS:
            raise ValueError("Too many fields")
        self._fields_c().insert_one(
            {
                "tenant": self.store.tenant,
                "cid": cid,
                "position": count,
                "label": label,
                "required": int(required),
                "max_length": limit,
            }
        )

    def answer(self, cid, index, value):
        fields = self.fields(cid)
        if not 0 <= index < len(fields):
            raise ValueError("Invalid field")
        fid, _, required, limit, _ = fields[index]
        if not value.strip() and required:
            raise ValueError("Required answer")
        if len(value) > (limit or MAX_ANSWER):
            raise ValueError("Answer too long")
        self._fields_c().update_one(
            {"_id": fid, "tenant": self.store.tenant, "cid": cid},
            {"$set": {"answer": value}},
        )

    def render(self, cid):
        fields = self.fields(cid)
        rows = [
            "META REQUEST — DRAFT FOR MANUAL REVIEW",
            "Review all answers and submit manually. No submission has been made.",
            "",
        ]
        if not fields:
            rows.append("No form fields have been entered.")
        for _, label, required, limit, answer in fields:
            missing = not answer or not answer.strip()
            mark = (
                "[MISSING REQUIRED]"
                if required and missing
                else "[not provided]"
                if missing
                else answer
            )
            rows.extend([label, mark, ""])
        evidence = [
            (d["name"], d["received"], d["bytes"], d["sha256"])
            for d in self.store.col("meta_evidence")
            .find({"tenant": self.store.tenant, "cid": cid})
            .sort("_id", 1)
        ]
        rows += ["Evidence inventory (local; attach manually in Meta):"]
        rows += [
            f"{name} | {received} | {size} bytes | SHA-256 {digest}"
            for name, received, size, digest in evidence
        ] or ["No evidence attached."]
        return "\n".join(rows)

    async def handle(self, action, value, msg, ctx, state, show):
        if action == "meta":
            state.clear()
            drafts = [
                (d["_id"], d["created"])
                for d in self._drafts()
                .find({"tenant": self.store.tenant}, {"created": 1})
                .sort("_id", -1)
                .limit(15)
            ]
            await show(
                "Meta request drafts. Enter only the form details you see; never send passwords, OTPs, cookies or session tokens.",
                [("New Meta case", "mnew")]
                + [
                    ("Resume " + created + " · " + cid[:6], "mopen:" + cid)
                    for cid, created in drafts
                ]
                + [("Home", "home")],
            )
            return True
        if action == "mnew":
            state.clear()
            state["meta_cid"] = self.create()
            await self.screen(state["meta_cid"], show)
            return True
        if action.startswith("mopen:"):
            cid = action[6:]
            self.state(cid)
            state.clear()
            state["meta_cid"] = cid
            await self.screen(cid, show)
            return True
        cid = state.get("meta_cid")
        if not cid:
            return False
        saved = self.state(cid)
        fields = self.fields(cid)
        if action == "moverview":
            saved = {"stage": "overview"}
        elif action == "madd":
            saved = {"stage": "label"}
        elif action == "mfieldedit":
            saved = {"stage": "fieldedit"}
        elif action.startswith("mfield:"):
            index = int(action[7:])
            if not 0 <= index < len(fields):
                raise ValueError("Invalid field")
            saved = {"stage": "label", "edit_index": index}
        elif action in ("mrequired", "moptional") and saved.get("stage") == "required":
            saved.update(stage="limit", required=action == "mrequired")
        elif action == "mback":
            stage = saved.get("stage")
            if stage == "limit":
                saved["stage"] = "required"
            elif stage == "required":
                saved["stage"] = "label"
            elif stage == "answer" and saved.get("index", 0) > 0:
                saved["index"] -= 1
            else:
                saved = {"stage": "overview"}
        elif action == "manswers":
            if not fields:
                raise ValueError("Add fields first")
            saved = {"stage": "answer", "index": 0}
        elif action.startswith("medit:"):
            index = int(action[6:])
            if not 0 <= index < len(fields):
                raise ValueError("Invalid field")
            saved = {"stage": "answer", "index": index}
        elif action == "medit":
            saved = {"stage": "edit"}
        elif action == "mskip" and saved.get("stage") == "answer":
            self.answer(cid, saved["index"], "")
            saved["index"] += 1
        elif action == "mlimitnone" and saved.get("stage") == "limit":
            self.add_field(
                cid, saved["label"], saved["required"], None, saved.get("edit_index")
            )
            saved = {"stage": "overview"}
        elif action == "mattach":
            saved = {"stage": "attach"}
        elif action == "mpreview":
            saved = {"stage": "preview", "page": 0}
        elif action.startswith("mpage:") and saved.get("stage") == "preview":
            saved["page"] = int(action[6:])
        elif action == "mexport":
            await msg.reply_document(
                self.render(cid).encode("utf-8"), filename="meta-answers-draft.txt"
            )
            saved = {"stage": "preview", "page": 0}
        elif action == "" and saved.get("stage") == "label":
            validate_label(value)
            saved.update(stage="required", label=value)
        elif action == "" and saved.get("stage") == "limit":
            if not value.isdecimal():
                raise ValueError("Enter a character limit")
            self.add_field(
                cid,
                saved["label"],
                saved["required"],
                int(value),
                saved.get("edit_index"),
            )
            saved = {"stage": "overview"}
        elif action == "" and saved.get("stage") == "answer":
            self.answer(cid, saved["index"], value)
            saved["index"] += 1
        elif action == "" and saved.get("stage") == "attach":
            file = msg.document or msg.video or (msg.photo[-1] if msg.photo else None)
            if not file or not file.file_size or file.file_size > LIMIT:
                raise ValueError("Send a supported file")
            name = getattr(file, "file_name", None) or (
                "photo.jpg" if msg.photo else "excerpt.mp4"
            )
            data = bytes(
                await (await ctx.bot.get_file(file.file_id)).download_as_bytearray()
            )
            if len(data) != file.file_size:
                raise ValueError("File size mismatch")
            self.store.attach(cid, name, data, meta=True)
            saved = {"stage": "overview"}
        else:
            return False
        if saved.get("stage") == "answer" and saved["index"] >= len(self.fields(cid)):
            saved = {"stage": "overview"}
        self.set_state(cid, saved)
        await self.screen(cid, show)
        return True

    async def screen(self, cid, show):
        saved = self.state(cid)
        fields = self.fields(cid)
        stage = saved.get("stage")
        nav = [("Back", "mback"), ("Cancel (keep draft)", "meta")]
        if stage == "overview":
            missing = sum(
                1 for _, _, req, _, ans in fields if req and not (ans or "").strip()
            )
            count = self.store.col("meta_evidence").count_documents(
                {"tenant": self.store.tenant, "cid": cid}
            )
            await show(
                f"Meta case {cid[:8]}\nFields: {len(fields)} · Missing required: {missing}\nEvidence: {count}\nNo information is sent to Meta.",
                [
                    ("Add Form Fields", "madd"),
                    ("Edit Form Fields", "mfieldedit"),
                    ("Enter Answers", "manswers"),
                    ("Edit Answers", "medit"),
                    ("Attach Evidence", "mattach"),
                    ("Preview", "mpreview"),
                    ("Drafts / Cancel", "meta"),
                ],
            )
        elif stage == "label":
            await show(
                "Send the exact field label shown by Meta. Never send passwords, OTPs, cookies or session tokens.",
                nav,
            )
        elif stage == "required":
            await show(
                "Is this field required or optional?\n" + saved["label"],
                [("Required", "mrequired"), ("Optional", "moptional")] + nav,
            )
        elif stage == "limit":
            await show(
                "Enter the field's maximum character count (1–12000), or choose No limit if not shown.",
                [("No limit shown", "mlimitnone")] + nav,
            )
        elif stage == "answer":
            index = saved["index"]
            _, label, required, limit, answer = fields[index]
            body = (
                f"Field {index + 1}/{len(fields)}\n{label}\n{'Required' if required else 'Optional'} · "
                + (
                    f"Max {limit} characters"
                    if limit
                    else f"Local maximum {MAX_ANSWER} characters"
                )
            )
            if answer is not None:
                body += "\nCurrent answer:\n" + (
                    (answer[:1200] + ("…" if len(answer) > 1200 else ""))
                    if answer
                    else "[skipped]"
                )
            buttons = ([] if required else [("Skip", "mskip")]) + nav
            await show(body, buttons)
        elif stage == "fieldedit":
            await show(
                "Choose a field to edit its label, requirement and limit:",
                [
                    (f"{i + 1}. {row[1][:45]}", f"mfield:{i}")
                    for i, row in enumerate(fields)
                ]
                + nav,
            )
        elif stage == "edit":
            await show(
                "Choose an answer to edit:",
                [
                    (f"{i + 1}. {row[1][:45]}", f"medit:{i}")
                    for i, row in enumerate(fields)
                ]
                + nav,
            )
        elif stage == "attach":
            await show(
                "Send a JPG, PNG, PDF, MP4 or UTF-8 TXT as a file (max 10 MiB). Evidence stays local; attach it to Meta yourself.",
                nav,
            )
        elif stage == "preview":
            text = self.render(cid)
            pages = [text[i : i + 1800] for i in range(0, len(text), 1800)]
            page = saved.get("page", 0)
            if not 0 <= page < len(pages):
                raise ValueError("Invalid page")
            buttons = [("Previous", f"mpage:{page - 1}")] if page else []
            if page + 1 < len(pages):
                buttons.append(("Next", f"mpage:{page + 1}"))
            buttons += [
                ("Export Answers", "mexport"),
                ("Open Meta Request", "url:" + META_URL),
                ("Back", "moverview"),
            ]
            await show(f"Preview {page + 1}/{len(pages)}\n\n" + pages[page], buttons)
