import SwiftUI

public struct AuthorizationSettings: View {
    private let authorization: DeviceAuthorization
    private let pl: Bool
    @State private var failed = false

    public init(_ authorization: DeviceAuthorization, polish: Bool) {
        self.authorization = authorization
        pl = polish
    }

    private func title(_ profile: AuthorizationProfile) -> String {
        switch profile {
        case .standard: pl ? "Standardowy" : "Standard"
        case .relaxed: pl ? "Łagodny" : "Relaxed"
        case .strict: pl ? "Ścisły" : "Strict"
        }
    }

    private func summary(_ profile: AuthorizationProfile) -> String {
        switch profile {
        case .standard: pl
            ? "Domyślny. Weryfikuj zgodę na realizację planu. Bez weryfikacji przy planowaniu, porządkowaniu, starcie zatwierdzonej pracy i zatrzymaniu."
            : "Default. Verify plan approval. Skip verification for planning, organizing, starting approved work and stopping."
        #if os(macOS)
        case .relaxed: pl
            ? "Na tym Macu wystarczy potwierdzenie planu z zakresem i budżetem. Na połączonych Macach nadal weryfikujemy tożsamość."
            : "Confirm bounded plans on this Mac with one click. Approving plans on paired Macs still requires verification."
        #else
        case .relaxed: pl
            ? "Tylko na zaufanym urządzeniu. Plany wewnętrzne z określonym zakresem i budżetem wymagają potwierdzenia bez weryfikacji."
            : "For trusted devices only. Confirm internal plans with a defined scope and budget without verifying your identity."
        #endif
        case .strict: pl
            ? "Weryfikuj także tworzenie planów Architect, łączenie, archiwizację, wyciszanie i sterowanie zadaniami."
            : "Also verify Architect planning, linking, archiving, muting and run controls."
        }
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Label(pl ? "Autoryzacja na tym urządzeniu" : "Authorization on this device", systemImage: "lock.shield")
                .font(.headline)
            ForEach(AuthorizationProfile.allCases, id: \.self) { option in
                let selected = authorization.profile == option
                Button {
                    failed = false
                    Task {
                        do { try await authorization.change(to: option, polish: pl) }
                        catch { failed = true }
                    }
                } label: {
                    HStack(alignment: .top, spacing: 10) {
                        Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                            .foregroundStyle(selected ? Color.studioAccent : .secondary)
                        VStack(alignment: .leading, spacing: 3) {
                            Text(title(option)).font(.subheadline.weight(.semibold))
                            Text(summary(option)).font(.callout).foregroundStyle(.secondary)
                        }
                    }
                    .multilineTextAlignment(.leading).fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(selected ? .isSelected : [])
                .accessibilityIdentifier("authorization-" + option.rawValue)
                .disabled(authorization.changing)
            }
            Divider()
            Text(pl
                 ? "Nowy dostęp, eksperymenty, decyzje blokujące, działania zewnętrzne, usuwanie i obniżenie ochrony zawsze wymagają weryfikacji. Uprawnienia na Macu pozostają bez zmian."
                 : "New access, experiments, blocking decisions, sensitive external actions, deletion and lowering protection always require verification. Host permissions stay the same.")
                .font(.footnote).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            if failed {
                Text(pl ? "Nie udało się potwierdzić zmiany. Profil pozostał bez zmian." : "Verification failed. Your profile is unchanged.")
                    .font(.footnote).foregroundStyle(.red)
            }
        }
    }
}

/// Keep explicit consent separate from the optional system authentication sheet.
public struct PlanConsentButton<Label: View>: View {
    private let pl: Bool
    private let review: Bool
    private let start: Bool
    private let target: String
    private let perform: () -> Void
    private let label: Label
    @State private var confirming = false

    public init(target: String, polish: Bool, review: Bool = false, start: Bool = false,
                perform: @escaping () -> Void, @ViewBuilder label: () -> Label) {
        self.target = target
        pl = polish
        self.review = review
        self.start = start
        self.perform = perform
        self.label = label()
    }

    private var title: String {
        if review { return pl ? "Uruchomić eksperymenty?" : "Run review and experiments?" }
        if start { return pl ? "Zatwierdzić i rozpocząć pracę?" : "Approve and start work?" }
        return pl ? "Zatwierdzić realizację planu?" : "Approve implementation?"
    }

    private var confirmTitle: String {
        if review { return pl ? "Uruchom eksperymenty" : "Run experiments" }
        if start { return pl ? "Zatwierdź i uruchom" : "Approve and start" }
        return pl ? "Zatwierdź" : "Approve"
    }

    private var message: String {
        if review {
            return pl ? "Mac wykona pokazane polecenia i do 4 wywołań modeli. Plan pozostanie niezatwierdzony."
                : "The Mac will run the listed commands and make up to 4 model calls. The plan stays unapproved."
        }
        let grant = pl ? "Zezwalasz na zmiany w pokazanym zakresie i budżecie." : "Allow changes within the displayed scope and budget."
        return grant + (start ? (pl ? " Praca rozpocznie się teraz." : " Work starts now.")
                              : (pl ? " Start wymaga osobnej decyzji." : " Start is a separate decision."))
    }

    public var body: some View {
        Button { confirming = true } label: { label }
            .alert(title, isPresented: $confirming) {
                Button(confirmTitle, action: perform)
                    .accessibilityIdentifier("plan-consent-confirm")
                Button(pl ? "Anuluj" : "Cancel", role: .cancel) {}
            } message: { Text(message + "\n\n" + target) }
    }
}
