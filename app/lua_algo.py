"""Sandboxed Lua feed ranking algorithm engine using Lupa."""
import datetime
from lupa import LuaRuntime, LuaError


DEFAULT_LUA_TEMPLATE = """-- Return a numeric score for each post (higher = ranked first)
-- Available fields: post.likes, post.boosts, post.replies, post.age_hours, post.content, post.has_media, post.author
function score(post)
  local engagement = (post.likes * 2) + (post.boosts * 3) + (post.replies * 1.5)
  local decay = post.age_hours + 1
  return (engagement + 1) / decay
end
"""


def _make_sandboxed_lua() -> LuaRuntime:
    lua = LuaRuntime(unpack_returned_tuples=True)
    # Strip dangerous globals
    lua.execute("""
        os = nil
        io = nil
        package = nil
        debug = nil
        dofile = nil
        loadfile = nil
        load = nil
        require = nil
        collectgarbage = nil
    """)
    return lua


def validate_lua_algorithm(lua_code: str) -> tuple[bool, str]:
    if not lua_code or not lua_code.strip():
        return False, "Lua code cannot be empty"
    if len(lua_code) > 16000:
        return False, "Lua code too large (max 16000 chars)"
    try:
        lua = _make_sandboxed_lua()
        lua.execute(lua_code)
        fn = lua.globals().score
        if fn is None:
            return False, "Lua script must define a `function score(post)`"
        sample = lua.table_from({
            "id": 1, "likes": 3, "boosts": 1, "replies": 2,
            "age_hours": 1.5, "content": "Hello Fediverse", "has_media": False, "author": "alice",
        })
        res = fn(sample)
        float(res)
        return True, ""
    except (LuaError, TypeError, ValueError) as exc:
        return False, f"Lua error: {exc}"


def rank_posts_with_lua(posts_data: list[dict], lua_code: str) -> list[dict]:
    lua = _make_sandboxed_lua()
    lua.execute(lua_code)
    score_fn = lua.globals().score
    if score_fn is None:
        raise ValueError("Missing score(post) function")

    now = datetime.datetime.utcnow()
    scored = []
    for p in posts_data:
        created_str = p.get("created_at", "")
        age_hours = 0.0
        if created_str:
            try:
                dt = datetime.datetime.fromisoformat(created_str.replace("Z", ""))
                age_hours = max(0.0, (now - dt).total_seconds() / 3600.0)
            except ValueError:
                pass
        post_tbl = lua.table_from({
            "id": p.get("id", 0),
            "likes": p.get("likes_count", 0),
            "boosts": p.get("boosts_count", 0),
            "replies": p.get("replies_count", 0),
            "age_hours": age_hours,
            "content": p.get("content", ""),
            "has_media": bool(p.get("media")),
            "author": p.get("author", {}).get("username", ""),
        })
        try:
            s = float(score_fn(post_tbl))
        except Exception:
            s = 0.0
        p_copy = dict(p)
        p_copy["algo_score"] = round(s, 4)
        scored.append((s, p_copy))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [item[1] for item in scored]
