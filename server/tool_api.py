"""Tool and user-action dispatch for SessionManager."""

from __future__ import annotations

import asyncio
from typing import Any

import providers
from records import _utc_now


class ToolApiMixin:
    """Tool and user-action dispatch for SessionManager."""

    async def call_tool(
        self,
        tool: str,
        args: dict[str, Any],
        director: str | None = None,
    ) -> dict[str, Any]:
        """A tool call from the model: policy, approval gates, and director scope apply."""
        name = str(tool)
        scope = args.get("scope")
        if name == "babysitter_spawn":
            tasks = args.get("tasks")
            if not tasks:
                tasks = [
                    {
                        "provider": args.get("provider", "claude"),
                        "prompt": args.get("prompt", ""),
                        "cwd": args.get("cwd"),
                        "model": args.get("model"),
                        "effort": args.get("effort"),
                        "name": args.get("name"),
                        "mode": args.get("mode"),
                        "tier": args.get("tier"),
                    }
                ]
            return await self.spawn(list(tasks), director=director)
        if name == "babysitter_status":
            return self.status(
                session_id=args.get("session_id"),
                provider=args.get("provider"),
                status_filter=args.get("status"),
                limit=int(args.get("limit", 100)),
                director=director,
                scope=scope,
            )
        if name == "babysitter_approvals":
            return self.list_approvals(
                status_filter=str(args.get("status", "pending")),
                director=director,
                scope=scope,
            )
        if name == "babysitter_decide":
            return await self.decide_approval(
                approval_id=str(args["approval_id"]),
                decision=str(args["decision"]),
                note=args.get("note"),
                director=director,
                scope=scope,
                trusted=False,
            )
        if name == "babysitter_set_mode":
            return await self.set_mode(
                session_id=str(args["session_id"]),
                mode=str(args["mode"]),
                prompt=args.get("prompt"),
                trusted=False,
                director=director,
                scope=scope,
            )
        if name == "babysitter_send":
            return await self.send(
                prompt=str(args.get("prompt", "")),
                session_id=args.get("session_id"),
                provider=args.get("provider"),
                external_session_id=args.get("external_session_id"),
                cwd=args.get("cwd"),
                model=args.get("model"),
                effort=args.get("effort"),
                mode=args.get("mode"),
                trusted=False,
                tier=args.get("tier"),
                director=director,
                scope=scope,
            )
        if name == "babysitter_switch_model":
            return await self.switch_model(
                session_id=str(args["session_id"]),
                model=str(args["model"]),
                effort=args.get("effort"),
                prompt=args.get("prompt"),
                director=director,
                scope=scope,
            )
        if name == "babysitter_wait":
            raw_ids = args.get("session_ids") or []
            if isinstance(raw_ids, str):
                raw_ids = [raw_ids]
            return await self.wait(
                session_ids=[str(s) for s in raw_ids] or None,
                timeout_seconds=float(args.get("timeout_seconds", 300)),
                until=str(args.get("until", "all_done")),
                stop_on_approval=bool(args.get("stop_on_approval", True)),
                director=director,
                scope=scope,
            )
        if name == "babysitter_logs":
            return self.logs(
                session_id=args.get("session_id"),
                external_log_path=args.get("external_log_path"),
                tail=int(args.get("tail", 20)),
                director=director,
                scope=scope,
            )
        if name == "babysitter_stop":
            return await self.stop(
                session_id=args.get("session_id"),
                stop_all=bool(args.get("all", False)),
                director=director,
                scope=scope,
            )
        if name == "babysitter_config":
            return await self.update_config(
                max_concurrent=args.get("max_concurrent"),
                permission_mode=args.get("permission_mode"),
                default_models=args.get("default_models"),
                default_modes=args.get("default_modes"),
                extra_allow_patterns=args.get("extra_allow_patterns"),
                extra_deny_patterns=args.get("extra_deny_patterns"),
                model_policy=args.get("model_policy"),
                notify_webhook_url=args.get("notify_webhook_url"),
                custom_providers=args.get("custom_providers"),
                update_repo=args.get("update_repo"),
                update_channel=args.get("update_channel"),
                update_auto_check=args.get("update_auto_check"),
                update_check_interval=args.get("update_check_interval"),
                max_turns=args.get("max_turns"),
                director_defaults=args.get("director_defaults"),
                swarm_turn_budget=args.get("swarm_turn_budget"),
                swarm_idle_timeout=args.get("swarm_idle_timeout"),
                session_token_cap=args.get("session_token_cap"),
                daily_token_cap=args.get("daily_token_cap"),
                session_cost_cap=args.get("session_cost_cap"),
                daily_cost_cap=args.get("daily_cost_cap"),
                trusted=False,
            )
        if name == "babysitter_inbox":
            return self.inbox(
                ack=bool(args.get("ack", False)),
                limit=int(args.get("limit", 50)),
                director=director,
                scope=scope,
            )
        if name == "babysitter_providers":
            probe = bool(args.get("probe", False))
            return await asyncio.to_thread(
                self.provider_report,
                args.get("provider"),
                probe,
            )
        if name == "babysitter_model":
            return self.resolve_model_report(
                provider=args.get("provider"),
                tier=args.get("tier"),
                model=args.get("model"),
                action=str(args.get("action") or "resolve"),
            )
        if name == "babysitter_swarm":
            action = str(args.get("action") or "list").strip().lower()
            scope = args.get("scope")
            if action == "create":
                return await self.swarm_create(
                    name=str(args.get("name") or "swarm"),
                    members=list(args.get("members") or []),
                    director=director,
                    turn_budget=args.get("turn_budget"),
                )
            if action == "list":
                return self.swarm_list(director=director, scope=scope)
            swarm_id = str(args.get("swarm_id") or "")
            if not swarm_id:
                raise ValueError("'swarm_id' is required for this action.")
            if action == "status":
                return self.swarm_status(swarm_id, director=director, scope=scope)
            if action == "board":
                return self.swarm_board(
                    swarm_id,
                    limit=int(args.get("limit", 10)),
                    director=director,
                    scope=scope,
                )
            if action == "inbox":
                return self.swarm_inbox(
                    swarm_id,
                    ack=bool(args.get("ack", False)),
                    limit=int(args.get("limit", 10)),
                    director=director,
                    scope=scope,
                )
            if action == "dm":
                return await self.swarm_dm(
                    swarm_id,
                    to=str(args.get("to") or ""),
                    text=str(args.get("text") or ""),
                    director=director,
                    scope=scope,
                )
            if action == "post":
                return self.swarm_post(
                    swarm_id,
                    text=str(args.get("text") or ""),
                    director=director,
                    scope=scope,
                )
            if action == "stop":
                return await self.swarm_stop(swarm_id, director=director, scope=scope)
            raise ValueError(f"Unknown swarm action: {action}")
        if name == "babysitter_update":
            return await self.handle_update(args, trusted=False)
        if name == "babysitter_discover":
            rows = await asyncio.to_thread(
                providers.discover_existing_sessions,
                args.get("provider"),
                int(args.get("limit", 30)),
            )
            by_provider: dict[str, int] = {}
            for row in rows:
                key = str(row.get("provider", "unknown"))
                by_provider[key] = by_provider.get(key, 0) + 1
            breakdown = ", ".join(f"{n} {p}" for p, n in sorted(by_provider.items()))
            return {
                "count": len(rows),
                "summary": f"Found {len(rows)} existing session(s)"
                + (f" ({breakdown})" if breakdown else ""),
                "sessions": rows,
            }
        raise ValueError(f"Unknown tool: {name}")

    async def user_action(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        """An action from the user (the panel): the risky-prompt gate is skipped."""
        name = str(action)
        if name == "stop":
            return await self.stop(
                session_id=args.get("session_id"),
                stop_all=bool(args.get("all", False)),
                scope="all",
            )
        if name == "send":
            return await self.send(
                prompt=str(args.get("prompt", "")),
                session_id=args.get("session_id"),
                provider=args.get("provider"),
                external_session_id=args.get("external_session_id"),
                cwd=args.get("cwd"),
                model=args.get("model"),
                effort=args.get("effort"),
                mode=args.get("mode"),
                trusted=True,
                tier=args.get("tier"),
            )
        if name == "update":
            return await self.handle_update(args, trusted=True)
        if name == "inbox":
            return self.inbox(
                ack=bool(args.get("ack", False)),
                limit=int(args.get("limit", 50)),
                scope="all",
            )
        if name == "set_mode":
            return await self.set_mode(
                session_id=str(args["session_id"]),
                mode=str(args["mode"]),
                prompt=args.get("prompt"),
                trusted=True,
            )
        if name == "decide":
            return await self.decide_approval(
                approval_id=str(args["approval_id"]),
                decision=str(args["decision"]),
                note=args.get("note"),
                trusted=True,
            )
        if name == "config":
            return await self.update_config(
                max_concurrent=args.get("max_concurrent"),
                permission_mode=args.get("permission_mode"),
                default_models=args.get("default_models"),
                default_modes=args.get("default_modes"),
                extra_allow_patterns=args.get("extra_allow_patterns"),
                extra_deny_patterns=args.get("extra_deny_patterns"),
                model_policy=args.get("model_policy"),
                notify_webhook_url=args.get("notify_webhook_url"),
                custom_providers=args.get("custom_providers"),
                update_repo=args.get("update_repo"),
                update_channel=args.get("update_channel"),
                update_auto_check=args.get("update_auto_check"),
                update_check_interval=args.get("update_check_interval"),
                max_turns=args.get("max_turns"),
                director_defaults=args.get("director_defaults"),
                swarm_turn_budget=args.get("swarm_turn_budget"),
                swarm_idle_timeout=args.get("swarm_idle_timeout"),
                session_token_cap=args.get("session_token_cap"),
                daily_token_cap=args.get("daily_token_cap"),
                session_cost_cap=args.get("session_cost_cap"),
                daily_cost_cap=args.get("daily_cost_cap"),
                trusted=True,
            )
        if name == "swarm_list":
            return self.swarm_list(scope="all")
        if name == "swarm_status":
            return self.swarm_status(
                str(args["swarm_id"]),
                scope="all",
            )
        if name == "swarm_board":
            return self.swarm_board(
                str(args["swarm_id"]),
                limit=int(args.get("limit", 10)),
                scope="all",
            )
        if name == "swarm_inbox":
            return self.swarm_inbox(
                str(args["swarm_id"]),
                ack=bool(args.get("ack", False)),
                limit=int(args.get("limit", 10)),
                scope="all",
                trusted=True,
            )
        if name == "swarm_board_post":
            return self.swarm_post(
                str(args["swarm_id"]),
                text=str(args.get("text") or ""),
                scope="all",
                trusted=True,
            )
        if name == "swarm_dm":
            return await self.swarm_dm(
                str(args["swarm_id"]),
                to=str(args.get("to") or ""),
                text=str(args.get("text") or ""),
                scope="all",
                trusted=True,
            )
        if name == "swarm_stop":
            return await self.swarm_stop(str(args["swarm_id"]), scope="all", trusted=True)
        raise ValueError(f"Unknown action: {name}")

    async def public_snapshot(self) -> dict[str, Any]:
        """What the panel reads: sessions, approvals and counts, all compact."""
        status = self.status(limit=200, scope="all")
        approvals = self.list_approvals(status_filter="all", scope="all")
        return {
            "sessions": status["sessions"],
            "approvals": approvals["approvals"],
            "counts": status["counts"],
            "active_slots": status["active_slots"],
            "max_concurrent": status["max_concurrent"],
            "fetched_at": _utc_now(),
        }
