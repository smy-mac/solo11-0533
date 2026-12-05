CREATE TABLE scenes (
    id TEXT PRIMARY KEY,
    mode TEXT NOT NULL CHECK(mode IN ('joint','geometry','support','dock')),
    version INTEGER NOT NULL CHECK(version > 0),
    projection TEXT NOT NULL,
    FOREIGN KEY(id,version) REFERENCES events(scene,seq) DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE events (
    scene TEXT NOT NULL REFERENCES scenes(id),
    seq INTEGER NOT NULL CHECK(seq > 0),
    command TEXT NOT NULL,
    request TEXT NOT NULL,
    PRIMARY KEY(scene,seq),
    UNIQUE(scene,request)
);
CREATE TABLE receipts (
    scene TEXT NOT NULL,
    request_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    result TEXT NOT NULL,
    seq INTEGER,
    PRIMARY KEY(scene,request_id),
    FOREIGN KEY(scene,seq) REFERENCES events(scene,seq),
    UNIQUE(scene,seq)
);
CREATE TABLE bridge_poses (
    scene TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY(scene,seq,item),
    FOREIGN KEY(scene,seq) REFERENCES events(scene,seq)
);
CREATE TABLE obstacle_surveys (
    scene TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY(scene,seq,item),
    FOREIGN KEY(scene,seq) REFERENCES events(scene,seq)
);
CREATE TABLE motion_steps (
    scene TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY(scene,seq,item),
    FOREIGN KEY(scene,seq) REFERENCES events(scene,seq)
);
CREATE TABLE ground_samples (
    scene TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY(scene,seq,item),
    FOREIGN KEY(scene,seq) REFERENCES events(scene,seq)
);
CREATE TABLE support_checks (
    scene TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY(scene,seq,item),
    FOREIGN KEY(scene,seq) REFERENCES events(scene,seq)
);
CREATE TABLE door_observations (
    scene TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY(scene,seq,item),
    FOREIGN KEY(scene,seq) REFERENCES events(scene,seq)
);
CREATE TABLE couplings (
    scene TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY(scene,seq,item),
    FOREIGN KEY(scene,seq) REFERENCES events(scene,seq)
);
CREATE TABLE passenger_batches (
    scene TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY(scene,seq,item),
    FOREIGN KEY(scene,seq) REFERENCES events(scene,seq)
);
CREATE TABLE fault_cases (
    scene TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY(scene,seq,item),
    FOREIGN KEY(scene,seq) REFERENCES events(scene,seq)
);
CREATE TABLE evacuation_batches (
    scene TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY(scene,seq,item),
    FOREIGN KEY(scene,seq) REFERENCES events(scene,seq)
);
CREATE TABLE repair_checks (
    scene TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY(scene,seq,item),
    FOREIGN KEY(scene,seq) REFERENCES events(scene,seq)
);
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
CREATE TABLE state_history (
    scene TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY(scene,seq,item),
    FOREIGN KEY(scene,seq) REFERENCES events(scene,seq)
);
