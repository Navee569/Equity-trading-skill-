"""Hot-read per-account paper strategy preferences; protective exits are never paused."""
from __future__ import annotations
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
from .core import IST
from .strategy_contracts import LEGACY, CANDIDATES, PARTICIPATION, contract

PATH = Path('trader/settings/strategies.json')
CATALOG = {
 'intraday': [(LEGACY['intraday'], 'Legacy Intraday ORB'), (CANDIDATES['intraday'], 'Gemini Intraday ORB')],
 'swing': [(LEGACY['swing'], 'Legacy Momentum Swing'), (CANDIDATES['swing'], 'Gemini Donchian Swing'), (PARTICIPATION, 'Four-Stock Participation Swing')],
 'positional': [(LEGACY['positional'], 'Legacy Clenow Positional'), (CANDIDATES['positional'], 'Gemini Monthly Momentum')],
}

def validate(raw):
 if not isinstance(raw, dict) or set(raw) != {'mode', *CATALOG} or raw.get('mode') != 'PAPER_ONLY':
  raise ValueError('INVALID_STRATEGY_CONTROLS')
 for horizon, options in CATALOG.items():
  item = raw[horizon]
  if (not isinstance(item, dict) or set(item) != {'enabled','strategy_version'} or
      type(item['enabled']) is not bool or item['strategy_version'] not in dict(options)):
   raise ValueError('INVALID_OR_CROSS_HORIZON_STRATEGY_SELECTION')
 return deepcopy(raw)

def explicit(root):
 path = Path(root)/PATH
 if path.is_symlink():raise ValueError('STRATEGY_CONTROLS_SYMLINK')
 if not path.exists():return None
 if not path.is_file() or path.stat().st_size > 16000:raise ValueError('INVALID_STRATEGY_CONTROLS_FILE')
 return validate(json.loads(path.read_text(encoding='utf-8')))

def load(root):
 saved=explicit(root)
 if saved is not None:return saved
 # No persisted preference means no migration or activation. Derive display
 # defaults from this data root, never another paper account or source tree.
 root=Path(root);out={'mode':'PAPER_ONLY'}
 for horizon in CATALOG:
  out[horizon]={'enabled':True,'strategy_version':LEGACY[horizon]}
  path=root/('trader/state/paper-lifecycle.json' if horizon=='intraday' else f'trader/state/overnight/{horizon}/ledger.json')
  if path.is_file() and not path.is_symlink():
   state=json.loads(path.read_text(encoding='utf-8'));version=state.get('active_strategy_version',LEGACY[horizon]);contract(horizon,version);out[horizon]['strategy_version']=version
 if out['intraday']['strategy_version']==LEGACY['intraday']:
  p=root/'trader/settings/paper_lifecycle.json'
  if p.is_file():out['intraday']['strategy_version']=json.loads(p.read_text(encoding='utf-8')).get('intraday_strategy_version',LEGACY['intraday'])
 from .overnight_settings import load as overnight
 cfg=overnight(root)
 for horizon in ('swing','positional'):out[horizon]['enabled']=cfg['automation_enabled'] and cfg[horizon]['enabled']
 return validate(out)

def allows_buy(root,horizon,version=None):
 cfg=explicit(root)
 return cfg is None or (cfg[horizon]['enabled'] and (version is None or cfg[horizon]['strategy_version']==version))

def apply(state,horizon,root,now):
 """Caller owns ledger lock. Cancel BUY remainders, preserve every SELL/holding."""
 cfg=explicit(root)
 if cfg is None:return False
 preference=cfg[horizon];version=preference['strategy_version'];old=state.get('active_strategy_version',LEGACY[horizon]);changed=False
 from .auto_paper_broker import LocalPaperBroker
 broker=LocalPaperBroker(state,{})
 for order in list(broker.pending(side='BUY')):
  if not preference['enabled'] or order.get('strategy_version',LEGACY[horizon])!=version:
   broker.cancel(order,now,'STRATEGY_DISABLED_OR_CHANGED');changed=True
 if horizon!='intraday' and (not preference['enabled'] or old!=version):
  from .overnight_entry_controls import revoke_buy_state
  outcome=revoke_buy_state(state,horizon,now,reason='USER_WITHDREW_PENDING_BUYS');changed |= bool(outcome['newly_blocked_entry_ids'] or outcome['cancelled_pending_buys'])
  for batch in state.get('overnight_batches',[]):
   if batch.get('status')=='STAGED' and all(a.get('side')=='BUY' for a in batch['actions']):
    batch.update(status='CANCELLED',cancelled_at=now.isoformat(),cancellation_reason='STRATEGY_DISABLED_OR_CHANGED');changed=True
 if old!=version:
  from .strategy_contracts import active_contract_for_ledger
  state['active_strategy_version']=version;state['active_policy_versions']=active_contract_for_ledger(state,horizon,version)
  if version==CANDIDATES['swing']:
   for key,value in [('swing_drawdown_paused',False),('swing_equity_hwm_inr',None),('swing_drawdown_last_as_of',None)]:state.setdefault(key,value)
  history=state.setdefault('strategy_selection_audit',[]);history.append({'at':now.isoformat(),'from':old,'to':version,'scope':'FUTURE_BUYS_ONLY','paper_only':True});del history[:-100];changed=True
 return changed

def synchronize(root,horizon,now=None):
 if horizon=='intraday':return
 from .overnight_paper import _path,_load
 from .paper_lifecycle import _state_lock,_save
 path=_path(root,horizon)
 if explicit(root) is None or not path.is_file():return
 with _state_lock(path):
  state=_load(path,horizon)
  if apply(state,horizon,root,now or datetime.now(IST)):_save(path,state)
