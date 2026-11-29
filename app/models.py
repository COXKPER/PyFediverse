import datetime
from sqlalchemy import Column, Integer, String, Text, DateTime, Boolean, ForeignKey
from sqlalchemy.orm import relationship
from app.database import Base


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(64), unique=True, nullable=False, index=True)
    display_name = Column(String(128), default="")
    email = Column(String(256), unique=True, nullable=False)
    password_hash = Column(String(256), nullable=False)
    bio = Column(Text, default="")
    avatar_url = Column(String(512), default="")
    header_url = Column(String(512), default="")
    is_admin = Column(Boolean, default=False)
    is_banned = Column(Boolean, default=False)
    is_remote = Column(Boolean, default=False)
    remote_domain = Column(String(256), default="")
    # False until the signup verification link is followed. Only enforced when
    # the admin sets REQUIRE_EMAIL_VERIFICATION=1.
    email_verified = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    # ActivityPub fields
    public_key = Column(Text, default="")
    private_key = Column(Text, default="")
    ap_id = Column(String(512), default="")  # https://domain/users/username
    # Human profile page on the remote instance (actor doc's `url`), e.g.
    # https://remote/@bob — distinct from the JSON ap_id.
    remote_url = Column(String(512), default="")
    inbox_url = Column(String(512), default="")
    outbox_url = Column(String(512), default="")
    followers_url = Column(String(512), default="")
    following_url = Column(String(512), default="")

    posts = relationship("Post", back_populates="author", cascade="all, delete-orphan")
    followers = relationship("Follow", foreign_keys="Follow.following_id", back_populates="following")
    following = relationship("Follow", foreign_keys="Follow.follower_id", back_populates="follower")
    notifications = relationship("Notification", foreign_keys="Notification.user_id", back_populates="user", cascade="all, delete-orphan")


class Post(Base):
    __tablename__ = "posts"
    id = Column(Integer, primary_key=True, index=True)
    author_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    content = Column(Text, nullable=False)
    content_warning = Column(String(256), default="")
    visibility = Column(String(20), default="public")  # public, unlisted, followers, direct
    category = Column(String(32), default="general", index=True)
    in_reply_to_id = Column(Integer, ForeignKey("posts.id"), nullable=True)
    # AP id of the note being replied to. Set for replies to remote posts we
    # never ingested; inReplyTo must carry it verbatim or the peer cannot thread
    # the reply.
    in_reply_to_ap_id = Column(String(512), default="")
    ap_id = Column(String(512), default="", index=True)
    # Profile pin: pinned posts render first on the author's profile.
    pinned = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)

    author = relationship("User", back_populates="posts")
    replies = relationship("Post", backref="parent", remote_side=[id], lazy="selectin")
    media = relationship("Media", back_populates="post", cascade="all, delete-orphan")
    likes = relationship("Like", back_populates="post", cascade="all, delete-orphan")
    boosts = relationship("Boost", back_populates="post", cascade="all, delete-orphan")


class Media(Base):
    __tablename__ = "media"
    id = Column(Integer, primary_key=True, index=True)
    post_id = Column(Integer, ForeignKey("posts.id"), nullable=True)
    url = Column(String(512), nullable=False)
    media_type = Column(String(64), default="image")
    alt_text = Column(String(512), default="")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    post = relationship("Post", back_populates="media")


class Follow(Base):
    __tablename__ = "follows"
    id = Column(Integer, primary_key=True, index=True)
    follower_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    following_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    accepted = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    ap_id = Column(String(512), default="")

    follower = relationship("User", foreign_keys=[follower_id], back_populates="following")
    following = relationship("User", foreign_keys=[following_id], back_populates="followers")


class Like(Base):
    __tablename__ = "likes"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    post_id = Column(Integer, ForeignKey("posts.id"), nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    ap_id = Column(String(512), default="")

    post = relationship("Post", back_populates="likes")


class Bookmark(Base):
    __tablename__ = "bookmarks"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    post_id = Column(Integer, ForeignKey("posts.id"), nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    post = relationship("Post")


class Mute(Base):
    __tablename__ = "mutes"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    target_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class Boost(Base):
    __tablename__ = "boosts"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    post_id = Column(Integer, ForeignKey("posts.id"), nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    ap_id = Column(String(512), default="")

    post = relationship("Post", back_populates="boosts")


class Story(Base):
    """A 24-hour ephemeral status (ActivityPub Note with ephemeral:true + #story tag)."""
    __tablename__ = "stories"
    id = Column(Integer, primary_key=True, index=True)
    author_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    content = Column(Text, default="")
    media_url = Column(String(512), default="")
    media_type = Column(String(64), default="image")
    visibility = Column(String(20), default="followers")  # followers only, never public
    ap_id = Column(String(512), default="", index=True)
    ap_actor = Column(String(512), default="")  # remote attributedTo
    expires_at = Column(DateTime, nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    author = relationship("User")


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    endpoint = Column(String(1024), nullable=False)
    p256dh = Column(String(512), nullable=False)
    auth = Column(String(512), nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class Notification(Base):
    __tablename__ = "notifications"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    type = Column(String(32), nullable=False)  # follow, like, boost, reply, mention
    from_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    post_id = Column(Integer, ForeignKey("posts.id"), nullable=True)
    read = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    user = relationship("User", foreign_keys=[user_id], back_populates="notifications")


class Report(Base):
    __tablename__ = "reports"
    id = Column(Integer, primary_key=True, index=True)
    reporter_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    target_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    post_id = Column(Integer, ForeignKey("posts.id"), nullable=True)
    category = Column(String(64), default="other")  # spam, harassment, illegal, nsfw, other
    reason = Column(Text, nullable=False)
    status = Column(String(32), default="open")  # open, resolved, dismissed
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class Algorithm(Base):
    __tablename__ = "algorithms"
    id = Column(Integer, primary_key=True, index=True)
    author_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    name = Column(String(128), nullable=False)
    description = Column(Text, default="")
    lua_code = Column(Text, nullable=False)
    is_public = Column(Boolean, default=True)
    uses_count = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class BlockedDomain(Base):
    __tablename__ = "blocked_domains"
    id = Column(Integer, primary_key=True, index=True)
    domain = Column(String(256), unique=True, nullable=False, index=True)
    reason = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

class Setting(Base):
    __tablename__ = "settings"
    key = Column(String(64), primary_key=True)
    value = Column(Text, default="")
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)


class EmailToken(Base):
    """One-time emailed token.

    `purpose` is "verify" (confirm a signup email) or "magic" (passwordless
    sign-in, which may also create the account). Only a SHA-256 of the token is
    stored, so a leaked database cannot be replayed as a login.
    """
    __tablename__ = "email_tokens"
    id = Column(Integer, primary_key=True, index=True)
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    email = Column(String(256), nullable=False, index=True)
    purpose = Column(String(16), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
