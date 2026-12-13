"""Deterministic explanations. No external AI, fabricated statistics, or model calls."""
from .game_rules import RULES

TIPS={
 'spades':'Estimate your likely tricks before bidding. Follow suit and conserve strong cards when your partner is already winning, unless overtaking protects the contract.',
 'hearts':'Track the queen of spades and remaining hearts. Avoid taking penalty cards; sometimes a high card is safer early than late.',
 'euchre':'Count trump, including the left bower. Coordinate with your partner and save high trump for important tricks.',
 'cheat':'Compare the claimed rank with the cards you hold and the public claims. A bluff is a game mechanic, not a measure of honesty.',
}
def reply(question,game,history,live=None):
    q=question.lower()
    game=next((k for k in RULES if k in q or (k=='cheat' and 'bluff' in q)),game)
    status=history.get('status','unavailable')
    if any(w in q for w in ('progress','history','my stats','keep losing','performance','win rate')):
        stats=[s for s in history.get('games',[]) if not game or s.get('game')==game]
        if status!='available' or not stats:
            text='There is not enough verified match history to assess your progress yet. Complete a few games first.'
        else:
            lines=[]
            for s in stats[:8]:
                total=s.get('completed',s.get('played',0));wins=s.get('won',0)
                lines.append(f"{s.get('game','Game').title()}: {wins} wins in {total} completed matches"+(f" ({wins/total:.0%} win rate)." if total else "."))
            text='Your recorded performance:\n'+'\n'.join(lines)+'\nThese results alone do not establish why you won or lost.'
        text+='\n\nNext practice goal: '+TIPS.get(game,'Pick one tactic and compare results across several completed games.')
    elif any(w in q for w in ('pbm','principle','teamwork','comparative advantage','partner')):
        text='Principle-based learning: comparative advantage means using each teammate’s strengths; knowledge processes mean updating decisions as evidence changes; vision and alignment mean coordinating toward a shared objective. '+TIPS.get(game,'Set one measurable team goal and review it after the game.')
    elif game in RULES:
        text=RULES[game]+'\n\nPractice tip: '+TIPS[game]
    else:
        text='I can explain the implemented rules for Spades, Hearts, Euchre and Cheat, summarize your verified match history, and suggest teamwork or PBM practice goals. Choose a game in the catalog to see its full rules. Ask a specific question about one of those topics.'
    if live and game in TIPS and isinstance(live.get('actions'),list):
        text+='\n\nYour current turn has '+str(len(live['actions']))+' legal options. Use the highlighted controls; I will not make the move for you.'
    return {'text':text,'source':'Rule-based coach','history_status':status,'toolsUsed':[]}
