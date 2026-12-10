//+------------------------------------------------------------------+
//| FoxBridge.mq5                                                    |
//| File bridge between the Fox-Forex Python agent and this terminal.|
//| Replaces the official MetaTrader5 Python package, whose link     |
//| ("IPC") times out on recent terminal builds.                     |
//|                                                                  |
//| The agent writes  Common\Files\FoxBridge\req_<id>.txt            |
//| (key=value lines), this script answers resp_<id>.txt (JSON;      |
//| the "rates" answer is a JSON header line followed by CSV rows).  |
//+------------------------------------------------------------------+
#property copyright "Fox-Forex"
#property version   "1.00"
#property description "Answers the requests of the Fox-Forex agent (Common\\Files\\FoxBridge)"

#define BRIDGE_DIR "FoxBridge\\"

string g_keys[];
string g_vals[];

//--- helpers ---------------------------------------------------------
string Param(const string key, const string def = "")
  {
   for(int i = 0; i < ArraySize(g_keys); i++)
      if(g_keys[i] == key)
         return g_vals[i];
   return def;
  }

string J(const string s)
  {
   string t = s;
   StringReplace(t, "\\", "\\\\");
   StringReplace(t, "\"", "\\\"");
   StringReplace(t, "\r", " ");
   StringReplace(t, "\n", " ");
   return "\"" + t + "\"";
  }

string D(const double v) { return DoubleToString(v, 10); }
string L(const long v)   { return IntegerToString(v); }
string B(const bool v)   { return v ? "true" : "false"; }

bool ReadRequest(const string path)
  {
   ArrayResize(g_keys, 0);
   ArrayResize(g_vals, 0);
   int h = FileOpen(path, FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ);
   if(h == INVALID_HANDLE)
      return false;
   while(!FileIsEnding(h))
     {
      string line = FileReadString(h);
      int eq = StringFind(line, "=");
      if(eq <= 0)
         continue;
      int n = ArraySize(g_keys);
      ArrayResize(g_keys, n + 1);
      ArrayResize(g_vals, n + 1);
      g_keys[n] = StringSubstr(line, 0, eq);
      g_vals[n] = StringSubstr(line, eq + 1);
     }
   FileClose(h);
   return true;
  }

int OpenAnswer(const string id)
  {
   return FileOpen(BRIDGE_DIR + "tmp_" + id + ".txt", FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON);
  }

void PublishAnswer(const string id)
  {
   // write-then-rename: the agent never reads a half-written answer
   FileMove(BRIDGE_DIR + "tmp_" + id + ".txt", FILE_COMMON, BRIDGE_DIR + "resp_" + id + ".txt", FILE_COMMON | FILE_REWRITE);
  }

void Respond(const string id, const string body)
  {
   int h = OpenAnswer(id);
   if(h == INVALID_HANDLE)
     {
      Print("FoxBridge: cannot write answer ", id, " error ", GetLastError());
      return;
     }
   FileWriteString(h, body);
   FileClose(h);
   PublishAnswer(id);
  }

//--- commands --------------------------------------------------------
string CmdAccount()
  {
   return "{\"login\":" + L(AccountInfoInteger(ACCOUNT_LOGIN)) +
          ",\"server\":" + J(AccountInfoString(ACCOUNT_SERVER)) +
          ",\"currency\":" + J(AccountInfoString(ACCOUNT_CURRENCY)) +
          ",\"trade_mode\":" + L(AccountInfoInteger(ACCOUNT_TRADE_MODE)) +
          ",\"balance\":" + D(AccountInfoDouble(ACCOUNT_BALANCE)) +
          ",\"equity\":" + D(AccountInfoDouble(ACCOUNT_EQUITY)) +
          ",\"margin\":" + D(AccountInfoDouble(ACCOUNT_MARGIN)) +
          ",\"margin_free\":" + D(AccountInfoDouble(ACCOUNT_MARGIN_FREE)) +
          ",\"leverage\":" + L(AccountInfoInteger(ACCOUNT_LEVERAGE)) +
          ",\"trade_allowed\":" + B(AccountInfoInteger(ACCOUNT_TRADE_ALLOWED) != 0) +
          ",\"trade_expert\":" + B(AccountInfoInteger(ACCOUNT_TRADE_EXPERT) != 0) + "}";
  }

string CmdTerminal()
  {
   return "{\"name\":" + J(TerminalInfoString(TERMINAL_NAME)) +
          ",\"company\":" + J(TerminalInfoString(TERMINAL_COMPANY)) +
          ",\"path\":" + J(TerminalInfoString(TERMINAL_PATH)) +
          ",\"data_path\":" + J(TerminalInfoString(TERMINAL_DATA_PATH)) +
          ",\"commondata_path\":" + J(TerminalInfoString(TERMINAL_COMMONDATA_PATH)) +
          ",\"build\":" + L(TerminalInfoInteger(TERMINAL_BUILD)) +
          ",\"connected\":" + B(TerminalInfoInteger(TERMINAL_CONNECTED) != 0) +
          ",\"trade_allowed\":" + B(TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) != 0) +
          ",\"mql_trade_allowed\":" + B(MQLInfoInteger(MQL_TRADE_ALLOWED) != 0) + "}";
  }

string CmdSymbols()
  {
   string prefix = Param("group", "*");
   StringReplace(prefix, "*", "");
   string out = "[";
   bool first = true;
   int total = SymbolsTotal(false);
   for(int i = 0; i < total; i++)
     {
      string nm = SymbolName(i, false);
      if(prefix != "" && StringFind(nm, prefix) != 0)
         continue;
      out += (first ? "" : ",") + "{\"name\":" + J(nm) + "}";
      first = false;
     }
   return out + "]";
  }

string CmdSymbolInfo()
  {
   string nm = Param("name");
   bool custom = false;
   if(nm == "" || !SymbolExist(nm, custom))
      return "null";
   return "{\"name\":" + J(nm) +
          ",\"visible\":" + B(SymbolInfoInteger(nm, SYMBOL_VISIBLE) != 0) +
          ",\"trade_mode\":" + L(SymbolInfoInteger(nm, SYMBOL_TRADE_MODE)) +
          ",\"digits\":" + L(SymbolInfoInteger(nm, SYMBOL_DIGITS)) +
          ",\"point\":" + D(SymbolInfoDouble(nm, SYMBOL_POINT)) +
          ",\"trade_contract_size\":" + D(SymbolInfoDouble(nm, SYMBOL_TRADE_CONTRACT_SIZE)) +
          ",\"volume_min\":" + D(SymbolInfoDouble(nm, SYMBOL_VOLUME_MIN)) +
          ",\"volume_max\":" + D(SymbolInfoDouble(nm, SYMBOL_VOLUME_MAX)) +
          ",\"volume_step\":" + D(SymbolInfoDouble(nm, SYMBOL_VOLUME_STEP)) +
          ",\"trade_stops_level\":" + L(SymbolInfoInteger(nm, SYMBOL_TRADE_STOPS_LEVEL)) +
          ",\"filling_mode\":" + L(SymbolInfoInteger(nm, SYMBOL_FILLING_MODE)) + "}";
  }

string CmdSymbolSelect()
  {
   return B(SymbolSelect(Param("name"), Param("enable", "1") == "1"));
  }

string CmdTick()
  {
   MqlTick t;
   if(!SymbolInfoTick(Param("name"), t) || t.bid <= 0)
      return "null";
   return "{\"time\":" + L((long)t.time) + ",\"time_msc\":" + L(t.time_msc) +
          ",\"bid\":" + D(t.bid) + ",\"ask\":" + D(t.ask) + "}";
  }

void CmdRates(const string id)
  {
   string nm = Param("name");
   int count = (int)StringToInteger(Param("count", "500"));
   MqlRates r[];
   ArraySetAsSeries(r, false);
   ResetLastError();
   int got = CopyRates(nm, PERIOD_H1, 0, count, r);
   int err = GetLastError();
   int h = OpenAnswer(id);
   if(h == INVALID_HANDLE)
      return;
   FileWriteString(h, "{\"n\":" + IntegerToString(got) + ",\"err\":" + IntegerToString(err) + "}\r\n");
   for(int i = 0; i < got; i++)
      FileWriteString(h, L((long)r[i].time) + "," + D(r[i].open) + "," + D(r[i].high) + "," + D(r[i].low) + "," +
                      D(r[i].close) + "," + L(r[i].tick_volume) + "," + IntegerToString(r[i].spread) + "," +
                      L(r[i].real_volume) + "\r\n");
   FileClose(h);
   PublishAnswer(id);
  }

string PositionJson(const ulong tk)
  {
   return "{\"ticket\":" + L((long)tk) +
          ",\"identifier\":" + L(PositionGetInteger(POSITION_IDENTIFIER)) +
          ",\"time\":" + L(PositionGetInteger(POSITION_TIME)) +
          ",\"type\":" + L(PositionGetInteger(POSITION_TYPE)) +
          ",\"magic\":" + L(PositionGetInteger(POSITION_MAGIC)) +
          ",\"volume\":" + D(PositionGetDouble(POSITION_VOLUME)) +
          ",\"price_open\":" + D(PositionGetDouble(POSITION_PRICE_OPEN)) +
          ",\"sl\":" + D(PositionGetDouble(POSITION_SL)) +
          ",\"tp\":" + D(PositionGetDouble(POSITION_TP)) +
          ",\"profit\":" + D(PositionGetDouble(POSITION_PROFIT)) +
          ",\"swap\":" + D(PositionGetDouble(POSITION_SWAP)) +
          ",\"symbol\":" + J(PositionGetString(POSITION_SYMBOL)) +
          ",\"comment\":" + J(PositionGetString(POSITION_COMMENT)) + "}";
  }

string CmdPositions()
  {
   string sym = Param("symbol");
   long ticket = StringToInteger(Param("ticket", "0"));
   string out = "[";
   bool first = true;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong tk = PositionGetTicket(i);   // also selects the position
      if(tk == 0)
         continue;
      if(ticket > 0 && (long)tk != ticket)
         continue;
      if(sym != "" && PositionGetString(POSITION_SYMBOL) != sym)
         continue;
      out += (first ? "" : ",") + PositionJson(tk);
      first = false;
     }
   return out + "]";
  }

string CmdDeals()
  {
   long pos = StringToInteger(Param("position", "0"));
   if(!HistorySelectByPosition(pos))
      return "[]";
   string out = "[";
   bool first = true;
   int total = HistoryDealsTotal();
   for(int i = 0; i < total; i++)
     {
      ulong d = HistoryDealGetTicket(i);
      if(d == 0)
         continue;
      out += (first ? "" : ",") + "{\"ticket\":" + L((long)d) +
             ",\"position_id\":" + L(HistoryDealGetInteger(d, DEAL_POSITION_ID)) +
             ",\"entry\":" + L(HistoryDealGetInteger(d, DEAL_ENTRY)) +
             ",\"time\":" + L(HistoryDealGetInteger(d, DEAL_TIME)) +
             ",\"price\":" + D(HistoryDealGetDouble(d, DEAL_PRICE)) +
             ",\"volume\":" + D(HistoryDealGetDouble(d, DEAL_VOLUME)) +
             ",\"profit\":" + D(HistoryDealGetDouble(d, DEAL_PROFIT)) + "}";
      first = false;
     }
   return out + "]";
  }

string CmdOrderSend()
  {
   MqlTradeRequest q;
   MqlTradeResult r;
   ZeroMemory(q);
   ZeroMemory(r);
   q.action = (ENUM_TRADE_REQUEST_ACTIONS)(int)StringToInteger(Param("action", "1"));
   q.symbol = Param("symbol");
   q.volume = StringToDouble(Param("volume", "0"));
   q.type = (ENUM_ORDER_TYPE)(int)StringToInteger(Param("type", "0"));
   q.price = StringToDouble(Param("price", "0"));
   q.sl = StringToDouble(Param("sl", "0"));
   q.tp = StringToDouble(Param("tp", "0"));
   q.deviation = (ulong)StringToInteger(Param("deviation", "20"));
   q.magic = (ulong)StringToInteger(Param("magic", "0"));
   q.comment = Param("comment");
   q.type_time = (ENUM_ORDER_TYPE_TIME)(int)StringToInteger(Param("type_time", "0"));
   q.type_filling = (ENUM_ORDER_TYPE_FILLING)(int)StringToInteger(Param("type_filling", "0"));
   q.position = (ulong)StringToInteger(Param("position", "0"));
   ResetLastError();
   bool sent = OrderSend(q, r);
   int err = GetLastError();
   return "{\"sent\":" + B(sent) + ",\"retcode\":" + L((long)r.retcode) + ",\"order\":" + L((long)r.order) +
          ",\"deal\":" + L((long)r.deal) + ",\"price\":" + D(r.price) + ",\"volume\":" + D(r.volume) +
          ",\"comment\":" + J(r.comment) + ",\"last_error\":" + IntegerToString(err) + "}";
  }

//--- dispatcher ------------------------------------------------------
// returns true when the agent asked the bridge to stop
bool Handle(const string fname)
  {
   string path = BRIDGE_DIR + fname;
   string id = StringSubstr(fname, 4, StringLen(fname) - 8);   // req_<id>.txt
   if(!ReadRequest(path))
      return false;
   FileDelete(path, FILE_COMMON);
   string cmd = Param("cmd");
   if(cmd == "rates")
     {
      CmdRates(id);
      return false;
     }
   string body;
   bool quit = false;
   if(cmd == "ping")
      body = "{\"ok\":true,\"build\":" + L(TerminalInfoInteger(TERMINAL_BUILD)) + "}";
   else if(cmd == "account_info")
      body = CmdAccount();
   else if(cmd == "terminal_info")
      body = CmdTerminal();
   else if(cmd == "symbols")
      body = CmdSymbols();
   else if(cmd == "symbol_info")
      body = CmdSymbolInfo();
   else if(cmd == "symbol_select")
      body = CmdSymbolSelect();
   else if(cmd == "tick")
      body = CmdTick();
   else if(cmd == "positions")
      body = CmdPositions();
   else if(cmd == "deals")
      body = CmdDeals();
   else if(cmd == "order_send")
      body = CmdOrderSend();
   else if(cmd == "quit")
     {
      body = "{\"ok\":true}";
      quit = true;
     }
   else
      body = "{\"error\":" + J("unknown command " + cmd) + "}";
   Respond(id, body);
   return quit;
  }

void OnStart()
  {
   FolderCreate("FoxBridge", FILE_COMMON);
   Print("FoxBridge: listening in ", TerminalInfoString(TERMINAL_COMMONDATA_PATH), "\\Files\\FoxBridge");
   while(!IsStopped())
     {
      string names[];
      int n = 0;
      string fname;
      long h = FileFindFirst(BRIDGE_DIR + "req_*.txt", fname, FILE_COMMON);
      if(h != INVALID_HANDLE)
        {
         do
           {
            ArrayResize(names, n + 1);
            names[n] = fname;
            n++;
           }
         while(FileFindNext(h, fname));
         FileFindClose(h);
        }
      // oldest first: request ids carry a zero-padded counter
      for(int i = 1; i < n; i++)
         for(int j = i; j > 0 && StringCompare(names[j - 1], names[j]) > 0; j--)
           {
            string tmp = names[j];
            names[j] = names[j - 1];
            names[j - 1] = tmp;
           }
      for(int i = 0; i < n; i++)
         if(Handle(names[i]))
           {
            bool close_terminal = (Param("close_terminal") == "1");
            Print("FoxBridge: stopped by the agent");
            if(close_terminal)
               TerminalClose(0);
            return;
           }
      Sleep(50);
     }
  }
//+------------------------------------------------------------------+
