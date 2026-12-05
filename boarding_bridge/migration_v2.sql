CREATE TABLE team_rosters (
    scene TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY(scene,seq,item),
    FOREIGN KEY(scene,seq) REFERENCES events(scene,seq)
);
CREATE TABLE settlement_vouchers (
    scene TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY(scene,seq,item),
    FOREIGN KEY(scene,seq) REFERENCES events(scene,seq)
);
CREATE TABLE settlement_supplements (
    scene TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY(scene,seq,item),
    FOREIGN KEY(scene,seq) REFERENCES events(scene,seq)
);
