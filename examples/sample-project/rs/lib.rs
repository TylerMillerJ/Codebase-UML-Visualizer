use std::collections::HashMap;

#[derive(Debug, Clone)]
pub struct Account {
    pub id: u64,
    owner: String,
    balance: Money,
}

pub struct Money(i64);

pub enum Txn {
    Deposit(u64),
    Withdraw { amount: u64 },
}

pub trait Ledger: Send {
    fn apply(&mut self, t: &Txn) -> Result<(), String>;
}

impl Account {
    pub fn new(id: u64, owner: &str) -> Self {
        Account { id, owner: owner.to_string(), balance: Money(0) }
    }
    fn label<'a>(&'a self) -> &'a str { &self.owner }
}

impl Ledger for Account {
    fn apply(&mut self, t: &Txn) -> Result<(), String> {
        match t {
            Txn::Deposit(a) => self.credit(*a),
            _ => Err("no".into()),
        }
    }
}

impl Account {
    fn credit(&mut self, a: u64) -> Result<(), String> { println!("{}", 'x'); Ok(()) }
}

pub fn open_accounts() -> HashMap<u64, Account> {
    let mut m = HashMap::new();
    m.insert(1, Account::new(1, "a"));
    m
}
