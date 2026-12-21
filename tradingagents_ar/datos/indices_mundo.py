"""Componentes de los índices del mapa de calor (además del S&P 500, que está en sp500.json).

Cada fila: (símbolo que se muestra, símbolo en Yahoo Finance, nombre, sector).
- Nasdaq 100 y Dow Jones: composición según Wikipedia y S&P Dow Jones Indices (Alphabet reemplazó a Verizon en
  el Dow el 29/06/2026). Los sectores se toman del S&P 500 cuando la empresa está ahí.
- Euro Stoxx 50: composición según Wikipedia (diciembre de 2026).
- Brasil y Japón: las principales acciones del Ibovespa y del Nikkei 225 por tamaño (no la lista completa).
- Cripto y ETFs: selección de los más grandes y operados.
Si Yahoo no devuelve datos de un símbolo, ese activo simplemente no aparece.
"""

NDX = """ADBE AMD ABNB ALNY GOOGL GOOG AMZN AEP AMGN ADI AAPL AMAT APP ARM ASML ALAB ADSK ADP AXON BKR BKNG AVGO CDNS CTAS
CSCO CCEP CMCSA CEG CPRT CRWV COST CRWD CSX DDOG DXCM FANG DASH EA EXC FAST FER FTNT GEHC GILD HON IDXX INTC INTU ISRG KDP
KLAC KHC LRCX LIN LITE MAR MRVL MELI META MCHP MU MSFT MSTR MDLZ MPWR MNST NBIS NFLX NVDA NXPI ORLY ODFL PCAR PLTR PANW
PAYX PYPL PDD PEP QCOM REGN RKLB ROP ROST SNDK STX SHOP SBUX SNPS TMUS TTWO TER TSLA TXN TRI VRTX WMT WBD WDC WDAY XEL""".split()
NDX_FUERA_SP500 = {   # sector de las que no están en el S&P 500
    "ALNY": ("Alnylam Pharmaceuticals", "Salud"), "APP": ("AppLovin", "Tecnología"), "ARM": ("Arm Holdings", "Tecnología"),
    "ASML": ("ASML Holding", "Tecnología"), "ALAB": ("Astera Labs", "Tecnología"), "CCEP": ("Coca-Cola Europacific", "Consumo básico"),
    "CRWV": ("CoreWeave", "Tecnología"), "FER": ("Ferrovial", "Industria"), "LITE": ("Lumentum", "Tecnología"),
    "MRVL": ("Marvell Technology", "Tecnología"), "MELI": ("Mercado Libre", "Consumo discrecional"),
    "MSTR": ("Strategy (MicroStrategy)", "Tecnología"), "NBIS": ("Nebius Group", "Tecnología"),
    "PDD": ("PDD Holdings", "Consumo discrecional"), "RKLB": ("Rocket Lab", "Industria"), "SHOP": ("Shopify", "Tecnología"),
    "SNDK": ("Sandisk", "Tecnología"), "TRI": ("Thomson Reuters", "Industria"), "WDC": ("Western Digital", "Tecnología"),
    "TEAM": ("Atlassian", "Tecnología"), "ZS": ("Zscaler", "Tecnología"),
    "EA": ("Electronic Arts", "Comunicaciones"), "WBD": ("Warner Bros. Discovery", "Comunicaciones"),
}
DOW = "AAPL AMGN AMZN AXP BA CAT CRM CSCO CVX DIS GOOGL GS HD HON IBM JNJ JPM KO MCD MMM MRK MSFT NKE NVDA PG SHW TRV UNH V WMT".split()

EUROPA = [
    ("ADS", "ADS.DE", "Adidas", "Consumo discrecional"), ("ADYEN", "ADYEN.AS", "Adyen", "Financiero"),
    ("AD", "AD.AS", "Ahold Delhaize", "Consumo básico"), ("AI", "AI.PA", "Air Liquide", "Materiales"),
    ("AIR", "AIR.PA", "Airbus", "Industria"), ("ALV", "ALV.DE", "Allianz", "Financiero"),
    ("ABI", "ABI.BR", "AB InBev", "Consumo básico"), ("ARGX", "ARGX.BR", "Argenx", "Salud"),
    ("ASML", "ASML.AS", "ASML", "Tecnología"), ("CS", "CS.PA", "Axa", "Financiero"), ("BAS", "BAS.DE", "BASF", "Materiales"),
    ("BAYN", "BAYN.DE", "Bayer", "Salud"), ("BBVA", "BBVA.MC", "BBVA", "Financiero"), ("SAN", "SAN.MC", "Banco Santander", "Financiero"),
    ("BMW", "BMW.DE", "BMW", "Consumo discrecional"), ("BNP", "BNP.PA", "BNP Paribas", "Financiero"),
    ("BN", "BN.PA", "Danone", "Consumo básico"), ("DBK", "DBK.DE", "Deutsche Bank", "Financiero"),
    ("DB1", "DB1.DE", "Deutsche Börse", "Financiero"), ("DHL", "DHL.DE", "DHL Group", "Industria"),
    ("DTE", "DTE.DE", "Deutsche Telekom", "Comunicaciones"), ("ENEL", "ENEL.MI", "Enel", "Servicios públicos"),
    ("ENI", "ENI.MI", "Eni", "Energía"), ("EL", "EL.PA", "EssilorLuxottica", "Salud"), ("RACE", "RACE.MI", "Ferrari", "Consumo discrecional"),
    ("RMS", "RMS.PA", "Hermès", "Consumo discrecional"), ("IBE", "IBE.MC", "Iberdrola", "Servicios públicos"),
    ("ITX", "ITX.MC", "Inditex", "Consumo discrecional"), ("IFX", "IFX.DE", "Infineon", "Tecnología"),
    ("INGA", "INGA.AS", "ING Group", "Financiero"), ("ISP", "ISP.MI", "Intesa Sanpaolo", "Financiero"),
    ("OR", "OR.PA", "L'Oréal", "Consumo básico"), ("MC", "MC.PA", "LVMH", "Consumo discrecional"),
    ("MBG", "MBG.DE", "Mercedes-Benz", "Consumo discrecional"), ("MUV2", "MUV2.DE", "Munich Re", "Financiero"),
    ("NDA", "NDA-FI.HE", "Nordea", "Financiero"), ("PRX", "PRX.AS", "Prosus", "Consumo discrecional"),
    ("RHM", "RHM.DE", "Rheinmetall", "Industria"), ("SAF", "SAF.PA", "Safran", "Industria"),
    ("SGO", "SGO.PA", "Saint-Gobain", "Industria"), ("SANOFI", "SAN.PA", "Sanofi", "Salud"), ("SAP", "SAP.DE", "SAP", "Tecnología"),
    ("SU", "SU.PA", "Schneider Electric", "Industria"), ("SIE", "SIE.DE", "Siemens", "Industria"),
    ("ENR", "ENR.DE", "Siemens Energy", "Industria"), ("TTE", "TTE.PA", "TotalEnergies", "Energía"),
    ("DG", "DG.PA", "Vinci", "Industria"), ("UCG", "UCG.MI", "UniCredit", "Financiero"),
    ("VOW3", "VOW3.DE", "Volkswagen", "Consumo discrecional"), ("WKL", "WKL.AS", "Wolters Kluwer", "Industria"),
]

_BR = """PETR4 Petrobras|Energía; PETR3 Petrobras ON|Energía; VALE3 Vale|Materiales; ITUB4 Itaú Unibanco|Financiero;
BBDC4 Bradesco|Financiero; BBAS3 Banco do Brasil|Financiero; B3SA3 B3|Financiero; ABEV3 Ambev|Consumo básico;
WEGE3 WEG|Industria; RENT3 Localiza|Consumo discrecional; SUZB3 Suzano|Materiales; GGBR4 Gerdau|Materiales;
CSNA3 CSN|Materiales; USIM5 Usiminas|Materiales; JBSS3 JBS|Consumo básico; BRFS3 BRF|Consumo básico;
RADL3 Raia Drogasil|Consumo básico; HAPV3 Hapvida|Salud; RDOR3 Rede D'Or|Salud; LREN3 Lojas Renner|Consumo discrecional;
MGLU3 Magazine Luiza|Consumo discrecional; ELET3 Eletrobras|Servicios públicos; EQTL3 Equatorial|Servicios públicos;
CMIG4 Cemig|Servicios públicos; CPFE3 CPFL Energia|Servicios públicos; SBSP3 Sabesp|Servicios públicos;
ENEV3 Eneva|Servicios públicos; PRIO3 PRIO|Energía; UGPA3 Ultrapar|Energía; VBBR3 Vibra Energia|Energía;
CSAN3 Cosan|Energía; RAIL3 Rumo|Industria; EMBR3 Embraer|Industria; KLBN11 Klabin|Materiales;
BBSE3 BB Seguridade|Financiero; SANB11 Santander Brasil|Financiero; BPAC11 BTG Pactual|Financiero; ITSA4 Itaúsa|Financiero;
VIVT3 Telefônica Brasil|Comunicaciones; TIMS3 TIM Brasil|Comunicaciones; TOTS3 Totvs|Tecnología; NTCO3 Natura|Consumo básico;
ASAI3 Assaí|Consumo básico; CRFB3 Carrefour Brasil|Consumo básico; MRVE3 MRV|Inmobiliario; CYRE3 Cyrela|Inmobiliario;
HYPE3 Hypera|Salud; COGN3 Cogna|Consumo discrecional; YDUQ3 Yduqs|Consumo discrecional; BRAV3 Brava Energia|Energía;
CMIN3 CSN Mineração|Materiales; SLCE3 SLC Agrícola|Consumo básico; SMTO3 São Martinho|Consumo básico;
MULT3 Multiplan|Inmobiliario; IGTI11 Iguatemi|Inmobiliario; CXSE3 Caixa Seguridade|Financiero; PSSA3 Porto Seguro|Financiero;
ALOS3 Allos|Inmobiliario; TAEE11 Taesa|Servicios públicos; EGIE3 Engie Brasil|Servicios públicos; AURE3 Auren|Servicios públicos;
RECV3 PetroReconcavo|Energía; VAMO3 Vamos|Industria; MOTV3 Motiva|Industria; DIRR3 Direcional|Inmobiliario;
SMFT3 Smart Fit|Consumo discrecional; FLRY3 Fleury|Salud; CPLE6 Copel|Servicios públicos; BRKM5 Braskem|Materiales"""
BRASIL = [(c, c + ".SA", n, s) for c, n, s in
          ((x.split(" ", 1)[0], x.split(" ", 1)[1].split("|")[0], x.split("|")[1]) for x in
           (y.strip() for y in _BR.replace("\n", " ").split(";")) if x)]

_JP = """7203 Toyota|Consumo discrecional; 6758 Sony|Consumo discrecional; 9984 SoftBank Group|Comunicaciones;
8306 Mitsubishi UFJ|Financiero; 6861 Keyence|Tecnología; 9983 Fast Retailing|Consumo discrecional;
8035 Tokyo Electron|Tecnología; 6098 Recruit|Industria; 4063 Shin-Etsu Chemical|Materiales; 9432 NTT|Comunicaciones;
9433 KDDI|Comunicaciones; 7974 Nintendo|Comunicaciones; 6501 Hitachi|Industria; 8316 Sumitomo Mitsui|Financiero;
8411 Mizuho|Financiero; 7267 Honda|Consumo discrecional; 6902 Denso|Consumo discrecional; 4568 Daiichi Sankyo|Salud;
4502 Takeda|Salud; 4519 Chugai|Salud; 6367 Daikin|Industria; 6954 Fanuc|Industria; 6981 Murata|Tecnología;
7741 Hoya|Salud; 8058 Mitsubishi Corp|Industria; 8001 Itochu|Industria; 8031 Mitsui & Co|Industria;
8053 Sumitomo Corp|Industria; 8766 Tokio Marine|Financiero; 6503 Mitsubishi Electric|Industria;
7011 Mitsubishi Heavy|Industria; 6857 Advantest|Tecnología; 6723 Renesas|Tecnología; 6273 SMC|Industria;
4661 Oriental Land|Consumo discrecional; 2914 Japan Tobacco|Consumo básico; 2502 Asahi Group|Consumo básico;
3382 Seven & i|Consumo básico; 9020 JR East|Industria; 9022 JR Central|Industria; 8801 Mitsui Fudosan|Inmobiliario;
8802 Mitsubishi Estate|Inmobiliario; 5108 Bridgestone|Consumo discrecional; 7751 Canon|Tecnología; 6702 Fujitsu|Tecnología;
6752 Panasonic|Consumo discrecional; 4543 Terumo|Salud; 6594 Nidec|Industria; 5401 Nippon Steel|Materiales;
1605 Inpex|Energía; 5020 ENEOS|Energía; 9101 NYK Line|Industria; 9104 Mitsui OSK|Industria; 8591 Orix|Financiero;
7733 Olympus|Salud; 4452 Kao|Consumo básico; 7269 Suzuki|Consumo discrecional; 7201 Nissan|Consumo discrecional;
4901 Fujifilm|Tecnología; 9434 SoftBank Corp|Comunicaciones; 6762 TDK|Tecnología; 6146 Disco|Tecnología;
4503 Astellas|Salud; 6701 NEC|Tecnología; 8725 MS&AD|Financiero; 8630 Sompo|Financiero"""
# en Japón se muestra el nombre corto (los códigos numéricos no le dicen nada a nadie acá)
JAPON = [(n[:16], c + ".T", f"{n} ({c})", s) for c, n, s in
         ((x.split(" ", 1)[0], x.split(" ", 1)[1].split("|")[0], x.split("|")[1]) for x in
          (y.strip() for y in _JP.replace("\n", " ").split(";")) if x)]

_CR = """BTC Bitcoin|Capa 1; ETH Ethereum|Capa 1; XRP XRP|Pagos; BNB BNB|Exchanges; SOL Solana|Capa 1;
DOGE Dogecoin|Memes; ADA Cardano|Capa 1; TRX Tron|Capa 1; LINK Chainlink|DeFi e infraestructura; AVAX Avalanche|Capa 1;
XLM Stellar|Pagos; SHIB Shiba Inu|Memes; DOT Polkadot|Capa 1; BCH Bitcoin Cash|Pagos; LTC Litecoin|Pagos;
HBAR Hedera|Capa 1; NEAR NEAR|Capa 1; ICP Internet Computer|Capa 1; ETC Ethereum Classic|Capa 1; XMR Monero|Pagos;
AAVE Aave|DeFi e infraestructura; ATOM Cosmos|Capa 1; FIL Filecoin|DeFi e infraestructura; ALGO Algorand|Capa 1;
VET VeChain|DeFi e infraestructura; OP Optimism|DeFi e infraestructura; INJ Injective|DeFi e infraestructura;
CRO Cronos|Exchanges; UNI7083 Uniswap|DeFi e infraestructura; SUI20947 Sui|Capa 1; PEPE24478 Pepe|Memes;
TON11419 Toncoin|Capa 1; APT21794 Aptos|Capa 1"""
CRIPTO = [(c.split("7083")[0].split("20947")[0].split("24478")[0].split("11419")[0].split("21794")[0], c + "-USD", n, s)
          for c, n, s in ((x.split(" ", 1)[0], x.split(" ", 1)[1].split("|")[0], x.split("|")[1]) for x in
                          (y.strip() for y in _CR.replace("\n", " ").split(";")) if x)]

_ETF = {
    "Índices de EE.UU.": "SPY:S&P 500 QQQ:Nasdaq 100 DIA:Dow Jones IWM:Russell 2000 VTI:Total EE.UU. RSP:S&P 500 equiponderado",
    "Sectores de EE.UU.": "XLK:Tecnología XLF:Financiero XLE:Energía XLV:Salud XLI:Industria XLY:Consumo discrecional "
                          "XLP:Consumo básico XLU:Servicios públicos XLB:Materiales XLRE:Inmobiliario XLC:Comunicaciones SMH:Semiconductores",
    "Países": "EWZ:Brasil EWJ:Japón FXI:China EWG:Alemania EWU:Reino Unido INDA:India EWW:México EWY:Corea EWT:Taiwán "
              "EZA:Sudáfrica ARGT:Argentina EEM:Emergentes EFA:Desarrollados",
    "Materias primas": "GLD:Oro SLV:Plata USO:Petróleo UNG:Gas natural DBA:Agro CPER:Cobre URA:Uranio",
    "Bonos": "TLT:Tesoro +20 años IEF:Tesoro 7-10 años SHY:Tesoro 1-3 años HYG:Alto rendimiento LQD:Corporativos EMB:Emergentes TIP:Ajustados por inflación",
    "Temáticos y cripto": "ARKK:Innovación IBIT:Bitcoin ETHA:Ethereum ICLN:Energía limpia TAN:Solar",
}
ETFS = [(t.split(":")[0], t.split(":")[0], t.split(":", 1)[1].replace("_", " "), cat)
        for cat, s in _ETF.items() for t in __import__("re").findall(r"[A-Z]+:[^:]+?(?= [A-Z]+:|$)", s)]
