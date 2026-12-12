"""Publish slash commands at the scopes Telegram clients actually display."""
import logging
from telegram import (BotCommand, BotCommandScopeDefault, BotCommandScopeAllPrivateChats,
    BotCommandScopeAllGroupChats, BotCommandScopeAllChatAdministrators,
    BotCommandScopeChat, BotCommandScopeChatMember, MenuButtonCommands)

COMMANDS = [
        BotCommand("start","Open your diary"),
        BotCommand("beer","Record a quantity"),
        BotCommand("roll","Roll a random number: /roll 100"),
        BotCommand("stats","View personal statistics"),
        BotCommand("undo","Remove your last entry"),
        BotCommand("groupstats","View group activity"),
        BotCommand("session","Create or reopen a group session"),
        BotCommand("exportphotos","Download this chat’s saved images"),
        BotCommand("tip","Support CountBeer with Telegram Stars"),
        BotCommand("paysupport","Payment help and Stars refunds"),
        BotCommand("help","How to use CountBeer")]

async def register(bot):
    for scope in (BotCommandScopeDefault(), BotCommandScopeAllPrivateChats(),
                  BotCommandScopeAllGroupChats(), BotCommandScopeAllChatAdministrators()):
        for language in ('', 'en'):
            await bot.set_my_commands(COMMANDS,scope=scope,language_code=language)
    await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
    commands=await bot.get_my_commands(scope=BotCommandScopeAllGroupChats())
    if not {'roll', 'tip', 'paysupport'} <= {command.command for command in commands}:
        raise RuntimeError('Telegram did not retain the expected commands')
    logging.getLogger(__name__).warning('Telegram command menus updated; /roll, /tip and /paysupport verified')


async def refresh_for_chat(update, context):
    chat,user=update.effective_chat,update.effective_user
    scope=(BotCommandScopeChat(chat.id) if chat.type=='private'
           else BotCommandScopeChatMember(chat.id,user.id))
    languages={'',getattr(user,'language_code',None) or ''}
    for language in languages:
        await context.bot.set_my_commands(COMMANDS,scope=scope,language_code=language)
    if chat.type=='private':
        await context.bot.set_chat_menu_button(chat_id=chat.id,menu_button=MenuButtonCommands())
