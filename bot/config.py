import os
from urllib.parse import urlsplit, urlunsplit
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()

@dataclass(frozen=True)
class Settings:
    discord_token: str
    discord_application_id: str | None
    discord_guild_id: int | None
    supabase_url: str
    supabase_key: str
    cloudinary_cloud_name: str
    drop_every_messages: int
    discord_admin_user_id: int

    @classmethod
    def from_env(cls):
        required = ['DISCORD_TOKEN', 'SUPABASE_URL', 'SUPABASE_KEY']
        missing = [name for name in required if not os.getenv(name)]
        if missing:
            raise RuntimeError(f'Missing environment variables: {", ".join(missing)}')
        guild_id = os.getenv('DISCORD_GUILD_ID')
        return cls(
            discord_token=os.environ['DISCORD_TOKEN'],
            discord_application_id=os.getenv('DISCORD_APPLICATION_ID'),
            discord_guild_id=int(guild_id) if guild_id else None,
            supabase_url=urlunsplit((urlsplit(os.environ['SUPABASE_URL']).scheme, urlsplit(os.environ['SUPABASE_URL']).netloc, '', '', '')),
            supabase_key=os.environ['SUPABASE_KEY'],
            cloudinary_cloud_name=os.getenv('CLOUDINARY_CLOUD_NAME', 'dtpvjdolt'),
            drop_every_messages=int(os.getenv('DROP_EVERY_MESSAGES', '20')),
            discord_admin_user_id=int(os.getenv('DISCORD_ADMIN_USER_ID', '770227564442026024')),
        )

    def cloudinary_url(self, slug: str) -> str:
        return f'https://res.cloudinary.com/{self.cloudinary_cloud_name}/image/upload/lost-in-extraction-discord-game-1/weapons/{slug}.png'
