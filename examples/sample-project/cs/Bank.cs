using System;
namespace Bank {
    public interface IAccount { decimal Balance { get; } void Deposit(decimal amt); }

    public class Account : IAccount {
        public decimal Balance { get; private set; }
        private readonly Audit _audit = new Audit();

        [Obsolete("x")]
        public void Deposit(decimal amt) {
            Balance += amt;
            _audit.Record("deposit");
        }
    }

    public class Audit {
        public void Record(string s) { Console.WriteLine(s); }
    }
}
