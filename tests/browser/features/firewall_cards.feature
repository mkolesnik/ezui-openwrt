@slow
Feature: Firewall and address changes persist
  Background:
    Given I am logged in as admin

  Scenario: Disposable rules and fixed addresses apply and remove
    When I create the disposable VLAN network
    Then the disposable network is stored
    And empty lists on the disposable network show a message until adding
    When I add a fake rule on the disposable network
    Then the disposable network rule is stored as REJECT
    When I change the disposable network rule to ACCEPT
    Then the disposable network rule is stored as ACCEPT
    When I remove the disposable network rule
    Then the disposable network rule is gone
    When I add two fake fixed addresses on the disposable network
    Then both fake fixed addresses are stored
    When I add a fake device rule between those addresses
    Then the fake device rule is stored as REJECT
    When I change the fake device rule to ACCEPT
    Then the fake device rule is stored as ACCEPT
    When I remove the fake device rule
    Then the fake device rule is gone
    When I remove the fake fixed addresses
    Then the fake fixed addresses are gone
    When I add a fake fixed address on LAN
    Then the LAN fake fixed address is stored
    When I add a fake LAN rule aimed at that address
    Then the fake LAN rule is stored as REJECT
    When I change the fake LAN rule to ACCEPT
    Then the fake LAN rule is stored as ACCEPT
    When I remove the fake LAN rule and the LAN fixed address
    Then the fake LAN rule and fixed address are gone
    When I delete the disposable network
    Then the disposable network is gone

  Scenario: Rule rows apply immediately without refreshing the page
    When I add a fake WAN rule
    Then the fake WAN rule is on the page as REJECT
    When I change the fake WAN rule to ACCEPT
    Then the fake WAN rule is on the page as ACCEPT
    When I remove the fake WAN rule
    Then the fake WAN rule is gone from the page
    When I try a bad port on the internet card
    Then that port is not stored and the internet zone is unchanged
    When I create the disposable VLAN network
    Then the disposable network is stored
    When I add three fake rules on the disposable network
    Then those three fake rules are on the page
    When I change one disposable rule and remove another
    Then the changed disposable rule is ACCEPT and the removed one is gone
    When I add a fake global rule
    Then the fake global rule is on the page as REJECT
    When I change the fake global rule to ACCEPT
    Then the fake global rule is on the page as ACCEPT
    When I remove the fake global rule
    Then the fake global rule is gone from the page
    When I add three fake global rules
    Then those three fake global rules are on the page
    When I change one global rule and remove another
    Then the changed global rule is ACCEPT and the removed one is gone
    When I delete the disposable network
    Then the disposable network is gone

  Scenario: A device rule names both networks
    When I create the disposable VLAN network
    Then the disposable network is stored
    When I add one fake fixed address on the disposable network
    And I add a fake fixed address on LAN
    Then the LAN fake fixed address is stored
    When I save a cross-network device rule
    Then that device rule rejects btestnet to LAN on port 59998
    When I remove the cross-network device rules and the fake addresses
    Then the cross-network device rule is gone and stock is unchanged
    When I delete the disposable network
    Then the disposable network is gone

  Scenario: A port forward uses the device network and a protocol
    When I create the disposable VLAN network
    Then the disposable network is stored
    When I add one fake fixed address on the disposable network
    And I save a TCP port forward to that address
    Then that port forward is TCP to btestnet
    When I save that port forward as UDP only and then both
    Then that port forward allows TCP and UDP
    When I try to turn off both protocols on that port forward
    Then that port forward is still TCP and UDP
    When I remove that port forward and the fake address
    Then that port forward is gone and stock is unchanged
    When I delete the disposable network
    Then the disposable network is gone

  Scenario: Port-forward presets pre-fill the add row
    When I add a fake fixed address on LAN
    And I open the WAN port-forward add row
    Then the forward name input should be hidden by default
    And the forward preset list should include the curated service presets
    And the locale-aware preset sorter should reorder options
    When I choose the Storj forward preset
    Then the forward draft should use Storj Node on port 28967 with TCP and UDP
    When I turn off UDP on the prefilled forward
    Then the prefilled forward should keep TCP only
    When I select the LAN device for the forward
    And I submit the forward add row
    Then the added forward row should use the Storj preset name
    When I remove the added forward row
    And I choose the Custom forward preset
    Then the custom name input should be visible with a name placeholder
    When I submit the forward add row with an empty custom name
    Then the custom name input should be marked invalid
    When I choose the Plex forward preset
    Then the forward draft should use Plex Media Server on port 32400 with TCP only
    When I change the router port on the prefilled forward
    Then the device port should follow the router port
    When I dismiss the WAN forward add row
    Then the forward draft should be reset and hidden
    When I remove the fake LAN fixed address

  Scenario: Renaming a network keeps its rule and port forward
    When I create the disposable VLAN network
    And I add a fake rule on the disposable network
    And I add one fake fixed address on the disposable network
    And I save a TCP port forward to that address
    When I rename the disposable network
    Then that port forward is TCP to the renamed network
    And that rule can be changed on the renamed network
    Then that rule is stored as ACCEPT on the renamed network
    When I save that port forward as UDP only and then both
    Then that port forward allows TCP and UDP
    When I rename the disposable network back
    And I remove that rule
    And I remove that port forward and the fake address
    Then that port forward is gone and stock is unchanged
    And that rule is gone
    When I delete the disposable network
    Then the disposable network is gone

  Scenario: Zone policy and reach apply immediately
    When I create the disposable VLAN network
    Then the disposable network is stored
    When I change the disposable network firewall policy
    Then the disposable network firewall policy is stored
    When I remove the disposable network LAN reach
    Then the disposable network LAN reach is gone
    When I delete the disposable network
    Then the disposable network is gone

  Scenario: Cast and discovery switches reflect discovery across networks
    When I create the tagged disposable VLAN network for cast discovery
    Then the disposable network cast discovery switch is off
    When I turn on cast discovery
    Then cast discovery is saved with all non-WAN networks
    When I turn off cast discovery
    Then cast discovery is stopped and its rules are gone
    When I delete the disposable network
    Then the disposable network is gone
