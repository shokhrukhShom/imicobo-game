import Foundation

/// Finds the iMicobo relay on the local network by probing every host on the
/// phone's own /24 subnet for the /ping beacon. Takes ~1-2s, no typing.
///
/// (A browser page can't advertise a Bonjour service, so scanning is the only
/// zero-config option that keeps the receiver a plain web page.)
enum Discovery {

    /// The phone's own LAN IPv4 address, e.g. "10.0.0.108"
    static func localIP() -> String? {
        var addr: String?
        var ifaddr: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&ifaddr) == 0, let first = ifaddr else { return nil }
        defer { freeifaddrs(ifaddr) }

        for ptr in sequence(first: first, next: { $0.pointee.ifa_next }) {
            let flags = Int32(ptr.pointee.ifa_flags)
            guard (flags & IFF_UP) == IFF_UP, (flags & IFF_LOOPBACK) == 0 else { continue }
            guard ptr.pointee.ifa_addr.pointee.sa_family == UInt8(AF_INET) else { continue }
            let name = String(cString: ptr.pointee.ifa_name)
            guard name == "en0" || name == "en1" else { continue }   // Wi-Fi

            var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
            getnameinfo(ptr.pointee.ifa_addr,
                        socklen_t(ptr.pointee.ifa_addr.pointee.sa_len),
                        &host, socklen_t(host.count), nil, 0, NI_NUMERICHOST)
            addr = String(cString: host)
            break
        }
        return addr
    }

    /// Scan the /24 for a host answering GET /ping with {"app":"imicobo"}.
    static func findRelay(port: Int = 8080,
                          progress: ((Int) -> Void)? = nil,
                          done: @escaping (String?) -> Void) {
        guard let ip = localIP() else { done(nil); return }
        let parts = ip.split(separator: ".")
        guard parts.count == 4 else { done(nil); return }
        let prefix = parts[0...2].joined(separator: ".")

        let session: URLSession = {
            let c = URLSessionConfiguration.ephemeral
            c.timeoutIntervalForRequest = 1.2
            c.waitsForConnectivity = false
            return URLSession(configuration: c)
        }()

        let group = DispatchGroup()
        let lock = NSLock()
        var found: String?
        var checked = 0

        for host in 1...254 {
            let candidate = "\(prefix).\(host)"
            guard let url = URL(string: "http://\(candidate):\(port)/ping") else { continue }
            group.enter()
            session.dataTask(with: url) { data, _, _ in
                defer { group.leave() }
                lock.lock(); checked += 1; let c = checked; lock.unlock()
                progress?(c)
                guard let data,
                      let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                      obj["app"] as? String == "imicobo" else { return }
                lock.lock()
                if found == nil { found = "\(candidate):\(port)" }
                lock.unlock()
            }.resume()
        }

        group.notify(queue: .main) { done(found) }
    }
}
