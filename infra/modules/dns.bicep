// The DNS zone a private address needs, linked to the network people come from. A module, because the zone's name is
// only known once the Container Apps environment exists.
param zone string
param ip string
param networkId string

resource dns 'Microsoft.Network/privateDnsZones@2020-06-01' = {
  name: zone
  location: 'global'

  resource link 'virtualNetworkLinks' = {
    name: 'apptrace'
    location: 'global'
    properties: { registrationEnabled: false, virtualNetwork: { id: networkId } }
  }

  resource any 'A' = {
    name: '*'
    properties: { ttl: 3600, aRecords: [{ ipv4Address: ip }] }
  }
}
